"""Кнопки «🛒 Кворки»: придумать кворк и пример, поправить, заполнить форму, поставить после «✅»."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

from flbot.config import ROOT, Env, load_config
from flbot.core.filters import FilterEngine
from flbot.core.persona import Persona, load_persona, save_persona
from flbot.core.pipeline import Pipeline
from flbot.db import Database
from flbot.engine.base import EngineBusy
from flbot.engine.chain import PATIENT_STEP, PATIENT_WAIT_SEC, Chain
from flbot.market.drafts import PACKAGES, KworkDraft, fixed_options
from flbot.market.publisher import PublishResult
from flbot.telegram import bot as bot_module
from flbot.telegram.bot import BotApp
from tests.test_market import ANSWER, SAMPLE, Scripted
from tests.test_model_patience import quick_waits
from tests.test_sessions_transfer import FakeCallback
from tests.test_subscription import assert_well_formed
from tests.test_tz_files import TOKEN, Click, FakeBot, Note, callbacks

SETTINGS_PATH = ROOT / "config" / "settings.yaml"
PERSONA = Persona(
    name="Саня", skills=["телеграм боты на python", "парсеры сайтов"], tools=["python", "aiogram"]
)
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40
IDEAS = {
    "ideas": [
        "бот записи клиентов для барбершопа",
        "парсер цен конкурентов в таблицу",
        "бот напоминаний об оплате для репетитора",
        "выгрузка каталога сайта в Excel",
    ]
}


async def market_app(tmp_path, monkeypatch, answers=None, *, login: bool = True):
    """Бот с базой во временной папке: владелец — чат 1, анкета заполнена, рисунки — без браузера.
    Модель по умолчанию отвечает как настоящая: сначала идеи услуг, потом сам кворк."""
    monkeypatch.setattr(bot_module, "ROOT", tmp_path)
    db = await Database.open(tmp_path / "bot.db")
    engine = Scripted(answers or [IDEAS, ANSWER])
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    config = load_config(SETTINGS_PATH)
    app = BotApp(Env(telegram_bot_token=TOKEN), config, db, Pipeline(db, FilterEngine(config.filters), chain))
    app.bot = FakeBot()
    app.owner_id = 1
    await save_persona(db, 1, PERSONA)
    # Услуга на бирже уже стоит — новые кворки не «первые», проверка «для старта» к ним не относится.
    await db.kv_set(f"{bot_module.EXISTING_KV}:1", ["Настрою выгрузку из 1С"])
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
    # два вызова модели: идеи услуг по анкете, затем сам кворк — на первую идею, а не «вообще»
    assert engine.calls == 2 and "телеграм боты" in engine.prompts[0] and "Саня" in engine.prompts[0]
    assert f"({IDEAS['ideas'][0]})" in engine.prompts[1]
    caption = app.bot.photos[-1]
    assert f"«{ANSWER['title']}»" in caption and "2 500 ₽" in caption and "2 000 ₽" in caption
    data = last_markup(app)
    for prefix in (
        "kw:form:",
        "kw:price:",
        "kw:days:",
        "kw:more:",
        "kw:drop:",
        f"kw:edit:{await stored_id(db)}:title",
    ):
        assert any(item.startswith(prefix) for item in data), prefix
    assert "📝 <b>Описание</b>" in app.bot.sent[-1] and ANSWER["instruction"] in app.bot.sent[-1]
    saved = (await db.kv_get("kwork_drafts:1", {}))[await stored_id(db)]
    assert saved["draft"]["title"] == ANSWER["title"] and not saved.get("sent")
    assert not list((tmp_path / "workspace" / "market").iterdir())  # картинка отправлена — файл убран


async def test_without_a_questionnaire_a_kwork_is_invented_on_the_bots_own_skills(tmp_path, monkeypatch):
    app, db, engine = await market_app(tmp_path, monkeypatch)
    await save_persona(db, 1, Persona())
    await app.cb_market(Click(1, "kw:new"))
    # Раньше здесь было «Сначала заполни анкету» — и кворков не было вообще. Теперь анкета у каждого:
    # умения бота плюс то, что рассказал человек (здесь — ничего).
    assert engine.calls == 2 and "Сначала заполни анкету" not in "".join(app.bot.sent)
    saved = (await db.kv_get("kwork_drafts:1", {}))[await stored_id(db)]
    assert saved["draft"]["title"] == ANSWER["title"]
    assert (await load_persona(db, 1)).skills == []  # в базе — только слова человека, без базы бота
    assert "парсеры на Python" in engine.prompts[1]  # а модели ушла рабочая анкета — с базой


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
    assert "Сначала передай вход" in click.answers[0] and engine.calls == 2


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


# --- «✅ Поставить все на Kwork»: очередь ждущих кворков уходит после одного нажатия ---


TITLES = ("Бот для записи", "Парсер цен", "Выгрузка в Excel")


async def three_waiting(db, *, packed: bool = True) -> list[str]:
    """Три кворка ждут решения — придуманы по очереди; у каждого свои пакеты, если packed."""
    items = {}
    for number, title in enumerate(TITLES, 1):
        draft = KworkDraft(
            title=title,
            description=f"Сделаю {title.lower()} под вашу задачу.",
            instruction=f"Что нужно, чтобы начать: {title}",
            price=1000 + 500 * number,
            days=1 + number,
        )
        if packed:
            draft.package_texts = {key: f"Что входит: {title}" for key, _title in PACKAGES}
            draft.options = fixed_options(["Инструкция", "Правки после сдачи", "Поддержка неделю"])
        items[f"id{number}"] = {"draft": draft.to_dict(), "hint": "", "created": float(number)}
    await db.kv_set("kwork_drafts:1", items)
    return list(items)


def button_texts(markup) -> set[str]:
    return {button.text for row in markup.inline_keyboard for button in row}


def questions_of(app) -> list[list[str]]:
    """Кнопки всех сообщений с рядными клавиатурами (главное меню — не рядная)."""
    return [
        callbacks(markup)
        for markup in app.bot.markups
        if getattr(markup, "inline_keyboard", None) is not None
    ]


def publisher(outcomes: dict[str, PublishResult], calls: list[str]):
    """Подставная публикация: по названию кворка — чем кончилось; настоящая ходила бы на Kwork."""

    async def fake_publish(sessions, chat_id, draft):
        calls.append(draft.title)
        return outcomes.get(draft.title, PublishResult(True, PLACED))

    return fake_publish


PLACED = "✅ Кворк поставлен: теперь он проходит модерацию Kwork."


async def test_publish_all_puts_every_waiting_kwork_one_by_one(tmp_path, monkeypatch):
    app, db, engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db)
    note = Note(1, "🛒 Кворки")
    await app.cmd_kworks(note)
    assert "kw:go:all" in callbacks(note.sheets[0])
    assert "✅ Поставить все на Kwork (3)" in button_texts(note.sheets[0])
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    click = Click(1, "kw:go:all")
    await app.cb_market(click)
    assert click.answers == ["Ставлю на Kwork по очереди…"]
    assert calls == list(TITLES)  # в порядке придумывания, ни одного дважды
    stored = await db.kv_get("kwork_drafts:1", {})
    assert all(stored[item_id]["sent"] for item_id in ids)
    assert "Ставлю на Kwork по очереди: 3" in app.bot.sent[0]
    assert "📦 1 из 3: «Бот для записи»" in app.bot.sent[1] and PLACED in app.bot.sent[2]
    assert "📦 3 из 3: «Выгрузка в Excel»" in app.bot.sent[-3]
    assert "Готово: поставлено 3 из 3" in app.bot.sent[-1] and app.bot.markups[-1] == app.menu(1)
    assert not app._market_busy and 1 not in app._market_unconfirmed
    assert engine.calls == 0  # пакеты у кворков уже были — модель не понадобилась
    text, markup = await app.market_panel(1)  # всё поставлено — кнопки «поставить все» больше нет
    assert "Кворков ждут решения: 0" in text and "kw:go:all" not in callbacks(markup)


async def test_publish_all_adds_packages_to_kworks_invented_before_them(tmp_path, monkeypatch):
    """Кворки от 12.12 придуманы без пакетов: перед публикацией модели дописывается, что входит
    в «Эконом», «Стандарт» и «Бизнес» — как при открытии карточки."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db, packed=False)
    upgraded: list[str] = []

    async def fake_upgrade(chat_id, item_id, made):
        upgraded.append(item_id)

    monkeypatch.setattr(app, "upgrade_packages", fake_upgrade)
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    await app.cb_market(Click(1, "kw:go:all"))
    assert upgraded == ids and calls == list(TITLES)


async def test_publish_all_stops_at_the_first_problem_and_the_rest_wait(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db)
    calls: list[str] = []
    broken = PublishResult(False, "Форма заполнялась с ошибкой: TimeoutError")
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({TITLES[1]: broken}, calls))
    await app.cb_market(Click(1, "kw:go:all"))
    assert calls == list(TITLES[:2])  # третьего не трогали: решает человек
    stored = await db.kv_get("kwork_drafts:1", {})
    assert stored[ids[0]]["sent"] and not stored[ids[1]].get("sent") and not stored[ids[2]].get("sent")
    assert "Форма заполнялась с ошибкой" in app.bot.sent[-2] and "Парсер цен" in app.bot.sent[-2]
    assert "Остальные (2) ждут" in app.bot.sent[-1] and not app._market_busy
    # починилось — снова «Поставить все»: уходят только оставшиеся, поставленный не повторяется
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    before = len(app.bot.sent)
    await app.cb_market(Click(1, "kw:go:all"))
    assert calls == [*TITLES[:2], *TITLES[1:]]
    assert "Готово: поставлено 2 из 2" in app.bot.sent[-1]
    assert not any("Бот для записи" in text for text in app.bot.sent[before:])
    stored = await db.kv_get("kwork_drafts:1", {})
    assert all(stored[item_id]["sent"] for item_id in ids)


async def test_publish_all_asks_the_person_when_kwork_did_not_confirm(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db)
    calls: list[str] = []
    unconfirmed = PublishResult(
        False, "Kwork не подтвердил создание кворка", unconfirmed=True, after_text="Кворк создан"
    )
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({TITLES[1]: unconfirmed}, calls))
    await app.cb_market(Click(1, "kw:go:all"))
    assert calls == list(TITLES[:2]) and not (await db.kv_get("kwork_drafts:1", {}))[ids[1]].get("sent")
    questions = questions_of(app)
    assert [f"kw:yes:{ids[1]}", f"kw:no:{ids[1]}"] in questions  # «всё получилось?» — ему
    assert app._market_unconfirmed[1][1] == ids[1] and "Остальные (2) ждут" in app.bot.sent[-1]
    assert not app._market_busy
    await app.cb_market(Click(1, f"kw:yes:{ids[1]}"))  # подтвердил руками — отмечен, третий ждёт
    stored = await db.kv_get("kwork_drafts:1", {})
    assert stored[ids[1]]["sent"] and not stored[ids[2]].get("sent") and calls == list(TITLES[:2])

    # неясность на последнем: вопрос остаётся нижним сообщением, записки «остальные ждут» нет
    app.bot.sent.clear()
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({TITLES[2]: unconfirmed}, calls))
    await app.cb_market(Click(1, "kw:go:all"))
    assert calls == list(TITLES[:2]) + [TITLES[2]]
    assert questions_of(app)[-1] == [f"kw:yes:{ids[2]}", f"kw:no:{ids[2]}"]  # вопрос — нижним
    assert not any("Остальные" in text for text in app.bot.sent) and not app._market_busy


async def test_publish_all_button_needs_kwork_login_and_waiting_kworks(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch, login=False)
    await three_waiting(db)
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    note = Note(1, "🛒 Кворки")
    await app.cmd_kworks(note)
    assert "kw:go:all" not in callbacks(note.sheets[0])  # без входа на Kwork кнопки нет
    click = Click(1, "kw:go:all")  # …и по старой кнопке в чате она не сработает
    await app.cb_market(click)
    assert "Сначала передай вход" in click.answers[0] and not calls
    await db.kv_set(f"{bot_module.SESSIONS_KV}:1", {"kwork": True})
    await db.kv_set("kwork_drafts:1", {})
    click = Click(1, "kw:go:all")
    await app.cb_market(click)
    assert click.answers == ["Ждущих кворков нет"] and not calls and not app.bot.sent


async def test_waiting_kworks_are_named_on_the_home_screen(tmp_path, monkeypatch):
    """Одиннадцать придуманных кворков простояли две недели: на «Главном» о них не было строки."""
    app, db, _engine = await market_app(tmp_path, monkeypatch, login=False)

    async def advice(chat_id: int):
        return SimpleNamespace(title="Совет")

    monkeypatch.setattr(app, "assistant_step", advice)
    text, _muted = await app.home_text(1)
    assert "Кворки" not in text
    await three_waiting(db)
    text, _muted = await app.home_text(1)
    assert "🛒 Кворки: 3 кворка ждут решения — открой «🛒 Кворки»" in text  # без входа на Kwork
    note = Note(1, "🏠 Главное")
    await app.cmd_home(note)
    assert "home:publish" not in callbacks(note.sheets[0])  # и кнопки ставки нет
    await db.kv_set(f"{bot_module.SESSIONS_KV}:1", {"kwork": True})
    text, _muted = await app.home_text(1)
    assert "🛒 Кворки: 3 кворка ждут решения — поставь всех кнопкой ниже" in text
    assert_well_formed([text])
    note = Note(1, "🏠 Главное")
    await app.cmd_home(note)
    home = callbacks(note.sheets[0])
    assert home[home.index("home:side") + 1] == "home:publish"  # строкой сразу после трёх разделов
    labels = [button.text for row in note.sheets[0].inline_keyboard for button in row]
    assert "✅ Поставить все на Kwork (3)" in labels
    # …и нажатие ставит ту же очередь, что и кнопка с панели «🛒 Кворки»
    queued: list[int] = []

    async def publish_waiting(chat_id: int) -> int:
        queued.append(chat_id)
        return 3

    monkeypatch.setattr(app, "publish_waiting", publish_waiting)
    click = FakeCallback(1, "home:publish")
    await app.cb_home(click)
    assert queued == [1] and not app.bot.sent  # сами кворки уходят снимками, лишних слов нет
    assert bot_module._kworks(11) == "11 кворков" and bot_module._kworks(1) == "1 кворк"


SIBLINGS = (
    ("Сделаю адаптивную одностраничную сайт-визитку для бизнеса", "Структура, тексты, кнопка, форма."),
    ("Создам адаптивную одностраничную сайт-визитку", "Блоки, анимация, адаптив под телефон."),
    ("Создам лендинг на Tilda для вашего проекта", "Соберу лендинг в Tilda: блоки, формы, анимация."),
    ("Сделаю адаптивную одностраничную визитку под ваш бизнес", "О вас, услуги, контакты, карта."),
)


async def waiting_kworks(db, invented: tuple[tuple[str, str], ...]) -> dict[str, dict]:
    """Ждущие кворки с такими названиями и описаниями — придуманы по порядку, пакеты на месте."""
    items = {}
    for number, (title, description) in enumerate(invented, 1):
        draft = KworkDraft(
            title=title, description=description, instruction="Расскажите о задаче", price=1500, days=2
        )
        draft.package_texts = {key: f"Что входит: {title}" for key, _title in PACKAGES}
        draft.options = fixed_options(["Инструкция", "Правки после сдачи", "Поддержка неделю"])
        items[f"id{number}"] = {"draft": draft.to_dict(), "hint": "", "created": float(number)}
    await db.kv_set("kwork_drafts:1", items)
    return items


async def test_publish_all_skips_kworks_that_repeat_a_service_already_put(tmp_path, monkeypatch):
    """Партия от 14.12: дважды «адаптивную одностраничную сайт-визитку» с разными глаголами. Вторая и
    четвёртая — та же услуга, что первая: не ставятся, остаются в «🛒 Кворки» на решение человека."""
    app, db, engine = await market_app(tmp_path, monkeypatch)
    ids = list(await waiting_kworks(db, SIBLINGS))
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    await app.cb_market(Click(1, "kw:go:all"))
    assert calls == [SIBLINGS[0][0], SIBLINGS[2][0]]  # близнецов на форму не подавали
    stored = await db.kv_get("kwork_drafts:1", {})
    assert stored[ids[0]]["sent"] and stored[ids[2]]["sent"]
    assert not stored[ids[1]].get("sent") and not stored[ids[3]].get("sent")
    skipped = [text for text in app.bot.sent if "<b>не ставлю</b>" in text]
    assert "↷ 2 из 4" in skipped[0] and "↷ 4 из 4" in skipped[1]
    assert f"это та же услуга, что «{SIBLINGS[0][0]}», только другими словами" in skipped[0]
    assert f"«{SIBLINGS[1][0]}»" in skipped[0] and f"«{SIBLINGS[3][0]}»" in skipped[1]
    assert "Готово: поставлено 2 из 2" in app.bot.sent[-1] and "Ещё 2 не ставил" in app.bot.sent[-1]
    assert not app._market_busy and engine.calls == 0

    # снова «Поставить все»: остались одни близнецы — ничего не уходит, человек узнаёт почему
    app.bot.sent.clear()
    await app.cb_market(Click(1, "kw:go:all"))
    assert calls == [SIBLINGS[0][0], SIBLINGS[2][0]]
    assert "Ничего не ставил" in app.bot.sent[-1] and "(2)" in app.bot.sent[-1]
    assert app.bot.markups[-1] == app.menu(1) and not app._market_busy


async def test_publish_all_does_not_repeat_what_is_already_on_kwork(tmp_path, monkeypatch):
    """Уже стоящее на бирже — поставленное раньше этой кнопкой или прочитанное из кабинета — новый
    кворк не повторяет; разные услуги ставятся как ни в чём не бывало."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db)
    items = await db.kv_get("kwork_drafts:1", {})
    items[ids[0]]["sent"] = 1_700_000_000.0  # «Бот для записи» поставлен 12.12
    await db.kv_set("kwork_drafts:1", items)
    await db.kv_set(f"{bot_module.EXISTING_KV}:1", ["Выгрузка таблиц в Excel"])  # из кабинета
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    await app.cb_market(Click(1, "kw:go:all"))
    assert calls == [TITLES[1]]  # «Парсер цен» — единственный, кого на бирже нет
    assert "это та же услуга, что «Выгрузка таблиц в Excel»" in app.bot.sent[-2]
    assert "Готово: поставлено 1 из 1" in app.bot.sent[-1] and "Ещё 1 не ставил" in app.bot.sent[-1]
    stored = await db.kv_get("kwork_drafts:1", {})
    assert stored[ids[1]]["sent"] and not stored[ids[2]].get("sent")


async def test_other_variant_replaces_and_drop_removes(tmp_path, monkeypatch):
    app, db, engine = await invented(tmp_path, monkeypatch)
    first = await stored_id(db)
    await app.cb_market(Click(1, f"kw:more:{first}"))
    kept = await db.kv_get("kwork_drafts:1", {})
    assert first not in kept and len(kept) == 1  # старый убран, новый придуман
    assert ANSWER["title"] in engine.prompts[2]  # модель просили придумать заметно другое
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
    app, db, engine = await market_app(tmp_path, monkeypatch, [ANSWER])  # своя тема — идеи не нужны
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


class ByPrompt(Scripted):
    """Модель, которая отвечает по смыслу запроса: на просьбу об идеях — идеи (сначала заготовленные,
    потом новую партию), на просьбу о кворке — кворк с названием из подсказанной идеи."""

    def __init__(self) -> None:
        super().__init__(None)
        self.batches = [IDEAS, {"ideas": ["бот опросов для школы"]}]
        self.asked_ideas: list[str] = []
        self.kwork_hints: list[str] = []

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        self.prompts.append(user)
        if "Придумай 12 разных идей услуг." in user:
            self.asked_ideas.append(user)
            return json.dumps(self.batches.pop(0) if self.batches else {"ideas": ["ещё идея"]})
        found = re.search(r"Придумай один кворк \((.+?)\)\.", user)
        if found:
            self.kwork_hints.append(found.group(1))
        title = f"Сделаю {found.group(1).lower()}" if found else ANSWER["title"]
        first = "У продавца на бирже ещё нет отзывов" in user  # первые кворки — небольшие и недорогие
        return json.dumps(
            {**ANSWER, "title": title[:70], **({"price": 1500, "days": 1} if first else {})},
            ensure_ascii=False,
        )


async def test_each_new_kwork_takes_the_next_idea_and_old_ones_are_not_repeated(tmp_path, monkeypatch):
    app, db, engine = await market_app(tmp_path, monkeypatch)
    engine = ByPrompt()
    app.pipeline.chain.engines = [engine]

    for _ in range(3):
        await app.cb_market(Click(1, "kw:new"))
    assert len(engine.asked_ideas) == 1  # идеи придумались один раз, а тратятся по одной
    assert [hint for hint in engine.kwork_hints] == IDEAS["ideas"][:3]
    ideas = await db.kv_get("kwork_ideas:1")
    assert ideas["left"] == IDEAS["ideas"][3:] and ideas["used"] == IDEAS["ideas"]
    assert await db.kv_get("kwork_seen:1") == [f"Сделаю {idea}" for idea in IDEAS["ideas"][:3]]

    # та же база: четвёртая идея ещё не израсходована, а после неё модель просит новые
    app, db, _old = await market_app(tmp_path, monkeypatch)
    engine = ByPrompt()
    engine.batches = [{"ideas": ["бот опросов для школы"]}]  # партия идей закончилась — новая
    app.pipeline.chain.engines = [engine]
    await app.cb_market(Click(1, "kw:new"))
    await app.cb_market(Click(1, "kw:new"))
    assert engine.kwork_hints == [IDEAS["ideas"][3], "бот опросов для школы"]
    assert len(engine.asked_ideas) == 1 and "только что отверг" in engine.asked_ideas[0]
    for idea in IDEAS["ideas"]:  # все прошлые идеи — в списке «не повторяй»
        assert idea in engine.asked_ideas[0]
    assert len(await db.kv_get("kwork_seen:1")) == 5  # придуманное запомнено — не повторится


async def test_text_of_a_kwork_can_be_fixed_by_hand(tmp_path, monkeypatch):
    app, db, _engine = await invented(tmp_path, monkeypatch)
    item_id = await stored_id(db)
    click = Click(1, f"kw:edit:{item_id}:title")
    await app.cb_market(click)
    assert click.answers == [None]
    assert "Пришли одним сообщением новое название" in app.bot.sent[-1]

    note = Note(1, "Сделаю бота для автосалона.")  # точка в конце названия — не годится
    await app.on_text(note)
    assert "Так не годится" in note.answers[0] and "точкой" in note.answers[0]
    note = Note(1, "Сделаю бота для записи клиентов автосалона")
    await app.on_text(note)
    assert note.answers == []  # вместо разговора — новая карточка с кнопками
    assert "«Сделаю бота для записи клиентов автосалона»" in app.bot.photos[-1]
    stored = KworkDraft.from_dict((await db.kv_get("kwork_drafts:1", {}))[item_id]["draft"])
    assert stored.title == "Сделаю бота для записи клиентов автосалона"
    assert stored.description == ANSWER["description"]  # остальное не тронуто
    assert "Сделаю бота для записи клиентов автосалона" in await db.kv_get("kwork_seen:1")
    note = Note(1, "это уже не правка")  # режим правки погашен
    await app.on_text(note)
    assert "Не понял" in note.answers[0]

    click = Click(1, f"kw:edit:{item_id}:description")
    await app.cb_market(click)
    note = Note(1, "Коротко.")
    await app.on_text(note)
    assert "Так не годится" in note.answers[0] and "описание" in note.answers[0]
    note = Note(1, "стоп")
    await app.on_text(note)
    assert "без правки" in note.answers[0]
    sent = len(app.bot.sent)
    click = Click(1, f"kw:edit:{item_id}:volume")  # такого поля кнопкой не правят
    await app.cb_market(click)
    assert click.answers == [None] and len(app.bot.sent) == sent
    click = Click(2, f"kw:edit:{item_id}:title")  # чужой кворк
    await app.cb_market(click)
    assert "уже убрали" in click.answers[0]


async def test_invented_project_names_are_not_tools_in_a_sample(tmp_path, monkeypatch):
    from flbot.market.samples import SampleWork, Screen, sample_problems

    work = SampleWork(
        title="Пример: бот для доставки еды",
        category="Разработка и IT",
        section="Создание сайта",
        attribute="Новый сайт",
        screens=(Screen(kind="bot", heading="FoodExpressBot", items=("Клиент: Привет",) * 5),),
    )
    assert sample_problems(work, "Имя: Саня\nУмею: телеграм боты на python") == []
    assert sample_problems(
        SampleWork(title="x", screens=(Screen(kind="bot", heading="Сайт на Flutter", items=("a",) * 5),),
                   category="Разработка и IT", section="Создание сайта", attribute="Новый сайт"),
        "Имя: Саня\nУмею: телеграм боты на python",
    )  # настоящий инструмент, которого нет в анкете, — по-прежнему замечается


# --- сразу пять кворков ---


async def test_batch_button_makes_five_kworks_on_different_ideas(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    engine = ByPrompt()
    app.pipeline.chain.engines = [engine]
    note = Note(1, "🛒 Кворки")
    await app.cmd_kworks(note)
    assert "kw:batch" in callbacks(note.sheets[0]) and "Кворков на бирже ещё нет" in note.answers[0]

    await app.cb_market(Click(1, "kw:batch"))
    assert len(await db.kv_get("kwork_drafts:1", {})) == 5
    assert len(set(engine.kwork_hints)) == 5 and len(app.bot.photos) == 5  # пять разных, с обложками
    assert app.bot.sent[0] == bot_module.KWORKS_BY_BUTTON and "5 кворков ждут решения" in app.bot.sent[-1]


async def test_first_kworks_are_small_and_cheap_while_the_exchange_has_none(tmp_path, monkeypatch):
    """Кворков на бирже нет — отзывы брать неоткуда: первые заказы приходят на небольшую недорогую работу."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await db.kv_set(f"{bot_module.EXISTING_KV}:1", [])  # «📥 Взять с Kwork» увидел: услуг на бирже нет
    engine = ByPrompt()
    app.pipeline.chain.engines = [engine]
    await app.cb_market(Click(1, "kw:new"))
    draft = KworkDraft.from_dict((await db.kv_get("kwork_drafts:1", {}))[await stored_id(db)]["draft"])
    assert draft.price <= 1500 and draft.days <= 2 and engine.calls == 2  # без перегенераций
    assert "У продавца на бирже ещё нет отзывов" in engine.prompts[0]  # и идеи — небольшие
    assert bot_module.KWORK_STARTER_LINE in app.bot.photos[-1]
    click = Click(1, f"kw:price:{await stored_id(db)}")
    await app.cb_market(click)
    assert click.answers == ["Цена: теперь 2 000 ₽"]  # цену поднимает кнопка, когда пожелает
    assert bot_module.KWORK_STARTER_LINE not in app.bot.photos[-1]


async def test_batch_button_works_without_a_questionnaire(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    app.pipeline.chain.engines = [ByPrompt()]
    await save_persona(db, 1, Persona())
    await app.cb_market(Click(1, "kw:batch"))
    assert len(await db.kv_get("kwork_drafts:1", {})) == 5  # по базе бота, без рассказа человека


async def test_batch_stops_at_the_first_model_failure(tmp_path, monkeypatch):
    pauses = quick_waits(monkeypatch)  # перегрузку пережидают, но не вечно: человек ждёт
    app, db, _engine = await market_app(tmp_path, monkeypatch, [IDEAS, ANSWER, EngineBusy("перегрузка")])
    await app.cb_market(Click(1, "kw:batch"))
    assert len(await db.kv_get("kwork_drafts:1", {})) == 1  # первый успел, второго модель так и не дала
    assert sum(pauses) == PATIENT_WAIT_SEC and app.bot.sent.count(bot_module.MODEL_WAITING) == 1
    assert "Модель сейчас перегружена" in app.bot.sent[-2] and "1 кворок ждёт решения" in app.bot.sent[-1]


class Flaky(ByPrompt):
    """Как настоящая модель в часы перегрузки: на перечисленные по счёту запросы — «перегружена»."""

    def __init__(self, busy_at: list[int]) -> None:
        super().__init__()
        self.busy_at = busy_at

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        if self.calls + 1 in self.busy_at:
            self.calls += 1
            self.prompts.append(user)
            raise EngineBusy("сервис модели перегружен")
        return await super().complete(system, user, timeout_sec=timeout_sec)


async def test_kworks_wait_out_the_overloaded_model_and_the_person_presses_nothing(tmp_path, monkeypatch):
    """Журнал сервера: идея придумалась, а на кворке — «лимит запросов», и человек ушёл с пустыми руками."""
    pauses = quick_waits(monkeypatch)
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    engine = Flaky(busy_at=[3])  # идеи и первый кворк — сразу, второй — со второй попытки
    app.pipeline.chain.engines = [engine]
    await app.cb_market(Click(1, "kw:batch"))
    assert len(await db.kv_get("kwork_drafts:1", {})) == 5 and len(app.bot.photos) == 5
    assert pauses == [PATIENT_STEP] and app.bot.sent.count(bot_module.MODEL_WAITING) == 1
    assert "5 кворков ждут решения" in app.bot.sent[-1] and "не получилось" not in "".join(app.bot.sent)


async def test_a_card_dropped_while_the_model_was_busy_stays_dropped(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    engine = ByPrompt()
    app.pipeline.chain.engines = [engine]
    await app.cb_market(Click(1, "kw:new"))
    dropped = await stored_id(db)
    held, entered = asyncio.Event(), asyncio.Event()
    answer = engine.complete

    async def holding(system: str, user: str, *, timeout_sec: int = 90) -> str:
        entered.set()
        await held.wait()  # модель думает — минуты, если перегружена
        return await answer(system, user, timeout_sec=timeout_sec)

    engine.complete = holding
    making = asyncio.create_task(app.cb_market(Click(1, "kw:new")))
    await entered.wait()
    await app.cb_market(Click(1, f"kw:drop:{dropped}"))  # человек убрал карточку, не дожидаясь
    held.set()
    await making
    drafts = await db.kv_get("kwork_drafts:1", {})
    assert dropped not in drafts and len(drafts) == 1  # убранное не воскресло вместе с новым


async def test_second_press_while_kworks_are_being_made_starts_no_second_batch(tmp_path, monkeypatch):
    class Slow(ByPrompt):
        """Модель отвечает, только когда разрешат, — как настоящая: партия занимает пару минут."""

        def __init__(self) -> None:
            super().__init__()
            self.gate = asyncio.Event()

        async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
            await self.gate.wait()
            return await super().complete(system, user, timeout_sec=timeout_sec)

    app, db, _engine = await market_app(tmp_path, monkeypatch)
    engine = Slow()
    app.pipeline.chain.engines = [engine]
    first = asyncio.create_task(app.cb_market(Click(1, "kw:batch")))
    await asyncio.sleep(0.05)
    again = Click(1, "kw:batch")
    await app.cb_market(again)
    assert "Уже придумываю пять кворков" in again.answers[0]  # человек не думает, что кнопка умерла
    assert app.bot.sent == [bot_module.KWORKS_BY_BUTTON]

    engine.gate.set()
    await first
    assert len(await db.kv_get("kwork_drafts:1", {})) == 5  # одна партия, а не две вперемешку
    await app.cb_market(Click(1, "kw:batch"))  # партия кончилась — кнопка снова делает кворки
    assert len(await db.kv_get("kwork_drafts:1", {})) == 10


# --- сразу пять примеров ---


async def test_batch_button_draws_five_samples(tmp_path, monkeypatch):
    app, db, engine = await market_app(tmp_path, monkeypatch, [SAMPLE] * 5)
    note = Note(1, "🛒 Кворки")
    await app.cmd_kworks(note)
    assert "pf:batch" in callbacks(note.sheets[0]) and "Сразу 5 примеров" in note.answers[0]

    await app.cb_market(Click(1, "pf:batch"))
    assert len(await db.kv_get("pf_drafts:1", {})) == 5 and engine.calls == 5
    assert app.bot.sent[0] == bot_module.SAMPLES_GOING
    assert "5 примеров ждут решения" in app.bot.sent[-1] and "✅ Сохранить" in app.bot.sent[-1]
    assert len(app.bot.photos) >= 10  # у каждого примера — свои кадры в чате


async def test_samples_batch_stops_at_the_first_model_failure(tmp_path, monkeypatch):
    quick_waits(monkeypatch)
    app, db, _engine = await market_app(tmp_path, monkeypatch, [SAMPLE, EngineBusy("перегрузка")])
    await app.cb_market(Click(1, "pf:batch"))
    assert len(await db.kv_get("pf_drafts:1", {})) == 1  # первый успел, второго модель так и не дала
    assert "Модель сейчас перегружена" in app.bot.sent[-2] and "1 пример ждёт решения" in app.bot.sent[-1]


async def test_samples_batch_works_without_a_questionnaire(tmp_path, monkeypatch):
    app, db, engine = await market_app(tmp_path, monkeypatch, [SAMPLE] * 5)
    await save_persona(db, 1, Persona())
    await app.cb_market(Click(1, "pf:batch"))
    assert len(await db.kv_get("pf_drafts:1", {})) == 5 and engine.calls == 5


async def test_second_press_while_samples_are_being_drawn_starts_no_second_batch(tmp_path, monkeypatch):
    class Slow(Scripted):
        """Модель отвечает, только когда разрешат, — как настоящая: партия занимает пару минут."""

        def __init__(self) -> None:
            super().__init__([SAMPLE] * 5)
            self.gate = asyncio.Event()

        async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
            await self.gate.wait()
            return await super().complete(system, user, timeout_sec=timeout_sec)

    app, db, _engine = await market_app(tmp_path, monkeypatch)
    engine = Slow()
    app.pipeline.chain.engines = [engine]
    first = asyncio.create_task(app.cb_market(Click(1, "pf:batch")))
    await asyncio.sleep(0.05)
    again = Click(1, "pf:batch")
    await app.cb_market(again)
    assert "Уже рисую пять примеров" in again.answers[0]
    assert app.bot.sent == [bot_module.SAMPLES_GOING]

    engine.gate.set()
    await first
    assert len(await db.kv_get("pf_drafts:1", {})) == 5  # одна партия, а не две вперемешку
