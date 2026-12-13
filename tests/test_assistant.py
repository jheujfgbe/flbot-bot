"""Личный ассистент: совет по цифрам, разбор ниш и кворки в той рубрике, где сейчас берут."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from flbot.config import Env
from flbot.core import assistant
from flbot.core.assistant import (
    Facts,
    Niche,
    Verdict,
    answer_question,
    better_niche,
    facts_text,
    next_step,
    niche_table,
    numbers_text,
    parse_verdicts,
    ranked,
)
from flbot.engine.base import EngineBusy
from flbot.engine.chain import Chain
from flbot.market import drafts, publisher
from flbot.market.drafts import CATEGORY_NAME, KworkDraft, kwork_problems, system_prompt
from flbot.models import Order
from flbot.telegram import bot as bot_module
from flbot.telegram.keyboards import BTN_ASSISTANT, BTN_HELP, main_menu
from tests.test_market import ANSWER, Scripted
from tests.test_market_bot import PERSONA, market_app
from tests.test_tz_files import Click, Note, callbacks

CALM = "Юзабилити, тесты и помощь"
SLIDES = "Презентации и инфографика"
NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


def _orders(
    category: str, count: int, *, budget: float | None, offers: list[int], days_ago: float = 0
) -> list:
    return [
        {
            "category": category,
            "budget_min": budget,
            "fetched_at": (NOW - timedelta(days=days_ago)).isoformat(timespec="seconds"),
            "status": "passed",
            "raw": json.dumps({"offers": offers[index % len(offers)]}),
        }
        for index in range(count)
    ]


def _chain(engine) -> Chain:
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    return chain


# --- спрос по рубрикам ---


def test_niche_table_counts_demand_budget_and_rivals_and_leaves_feeds_out():
    busy = [70, 68, 69, 70, 67, 72, 69]
    orders = [
        *_orders("Разработка и IT", 118, budget=4000, offers=[26]),  # общая лента — не рубрика
        *_orders(CALM, 7, budget=2000, offers=[4, 30, 5, 40, 3, 60, 2]),
        *_orders(CATEGORY_NAME, 14, budget=5000, offers=busy),
        *_orders("Верстка", 3, budget=1500, offers=[48]),
        *_orders("Старая рубрика", 5, budget=900, offers=[10], days_ago=20),
    ]
    niches = niche_table(orders, days=7, now=NOW)
    names = [niche.category for niche in niches]
    assert "Разработка и IT" not in names and "Старая рубрика" not in names
    assert set(names) == {CALM, CATEGORY_NAME, "Верстка"}
    calm, bots = niches[0], niches[1]
    assert (calm.total, calm.per_day) == (7, 1.0) and calm.budget == 2000 and calm.rivals == 5
    assert calm.calm == pytest.approx(4 / 7)  # четыре заказа из семи — с пятью претендентами и меньше
    assert bots.rivals == 69 and bots.calm == 0
    assert calm.score > bots.score * 3  # меньше конкурентов при меньшем спросе — брать вероятнее


def test_ranked_and_better_niche_need_frequent_rubrics_where_the_bot_copes():
    calm = Niche(CALM, 7, 1.0, 2000, 5, 0.57)
    bots = Niche(CATEGORY_NAME, 14, 2.0, 5000, 69, 0.0)
    rare = Niche("Верстка", 3, 0.4, 1500, 48, 0.0)
    slides = Niche(SLIDES, 11, 1.6, 3500, 20, 0.3)
    good = Verdict(85, 2, "баг-репорт пишется по чек-листу", "Проверю сайт на ошибки")
    verdicts = {CALM: good, SLIDES: Verdict(20, 6, "нужен дизайн, а бот его не делает", "—")}
    rows = ranked([calm, bots, rare, slides], verdicts)
    # верстка редкая, презентации — не по боту
    assert [niche.category for niche, _ in rows] == [CALM, CATEGORY_NAME]
    assert dict((niche.category, verdict) for niche, verdict in rows)[CATEGORY_NAME] is None  # не оценили
    assert better_niche(rows, bots) == (calm, good)
    # рубрика лучше лишь в полтора раза с небольшим — не повод переводить кворки
    almost = Niche("Доработка и настройка сайта", 21, 3.0, 3000, 80, 0.0)
    assert bots.score < almost.score < bots.score * assistant.NICHE_EDGE
    fixer = Verdict(90, 3, "починит", "—")
    assert better_niche([(almost, fixer)], bots) is None
    assert better_niche([(almost, fixer)], None) == (almost, fixer)  # нынешней нет в данных — хватает и такой
    home_rubric = (bots, Verdict(95, 2, "родная", "—"))
    assert better_niche([home_rubric], None) is None  # звать в ту же рубрику незачем


def test_verdicts_keep_only_the_rubrics_that_were_asked_about():
    raw = json.dumps(
        {
            "rubrics": [
                {"category": CALM, "fit": "88", "hours": 2.4, "why": "типичный заказ — отчёт об ошибках",
                 "idea": "Проверю сайт на ошибки и сломанные ссылки"},
                {"category": "Выдуманная рубрика", "fit": 100, "hours": 1, "why": "-", "idea": "-"},
                {"category": CATEGORY_NAME, "fit": 400, "hours": "много", "why": None, "idea": 5},
                {"category": CALM, "fit": 10, "hours": 1, "why": "вторая запись не считается", "idea": ""},
                "не словарь",
            ]
        }
    )
    verdicts = parse_verdicts(raw, [CALM, CATEGORY_NAME])
    assert set(verdicts) == {CALM, CATEGORY_NAME}
    assert verdicts[CALM] == Verdict(88, 2, "типичный заказ — отчёт об ошибках",
                                     "Проверю сайт на ошибки и сломанные ссылки")
    assert verdicts[CATEGORY_NAME].fit == 100 and verdicts[CATEGORY_NAME].hours == 1
    assert parse_verdicts("модель ответила прозой", [CALM]) == {}


# --- что делать сейчас ---


def test_next_step_walks_the_path_from_the_login_to_the_orders():
    """Порядок советов и есть логика: сначала то, без чего следующего шага нет. Анкета — не условие:
    в её основе умения самого бота, поэтому рассказ о себе — совет в конце, а не первый шаг."""
    ready = Facts(
        persona=True,
        kwork_login=True,
        logins=("kwork", "flru"),
        kworks_on_exchange=5,
        samples_saved=5,
        sent_total=8,
        viewed=4,
        orders=1,
        shown_week=120,
    )
    # входов нет ни на одну биржу — первый шаг вход на любую из них, не на Kwork
    empty = next_step(Facts())
    assert empty.title == "Войди на биржу" and empty.callback == "ast:login" and "Kwork" not in empty.text
    assert next_step(Facts(persona=True)).callback == "ast:login"  # пустая анкета больше не задерживает
    # вход есть, но не на Kwork: шагов про кворки и примеры нет — сразу про отклики
    elsewhere = next_step(Facts(logins=("flru", "mql5"), sent_total=0, shown_week=120))
    assert elsewhere.title == "Отправь первый отклик" and "Кворки и примеры" not in elsewhere.text
    first = next_step(Facts(persona=True, kwork_login=True))
    assert first.title == "Сделай первые кворки" and first.callback == "kw:batch"
    waiting = next_step(Facts(persona=True, kwork_login=True, kworks_waiting=3))
    assert waiting.title == "Поставь кворки на биржу" and "3 кворка" in waiting.text
    empty = next_step(Facts(persona=True, kwork_login=True, kworks_on_exchange=2, samples_waiting=2))
    assert empty.title == "Сохрани примеры работ" and "2 примера" in empty.text
    no_samples = next_step(Facts(persona=True, kwork_login=True, kworks_on_exchange=2))
    assert no_samples.title == "Добавь примеры работ" and no_samples.callback == "pf:batch"
    silent = next_step(replace(ready, sent_total=0, viewed=0, orders=0))
    assert silent.title == "Отправь первый отклик" and silent.callback == "home:orders"
    slow = next_step(replace(ready, sent_total=2, orders=0))
    assert slow.title == "Включи авто-режим" and slow.callback == "mode:auto"
    assert next_step(replace(ready, sent_total=2, orders=0, auto=True)).title != "Включи авто-режим"
    # владельцу платного бота автоматики не положено — ассистент её не предлагает
    assert next_step(replace(ready, sent_total=2, orders=0, automation=False)).title != "Включи авто-режим"
    quiet = next_step(replace(ready, sent_total=0, viewed=0, orders=0, automation=False))
    assert "авто-режим" not in quiet.text and "авто-режиму" in silent.text
    assert next_step(replace(ready, viewed=1)).title == "Отклики открывают редко"
    assert next_step(replace(ready, orders=0)).title == "Тебя читают, но не берут"
    calm = Niche(CALM, 7, 1.0, 2000, 5, 0.57)
    rated = Verdict(85, 2, "отчёт по чек-листу.", "Проверю сайт")
    niche_step = next_step(replace(ready, niche=(calm, rated)))
    assert niche_step.title == f"Кворки в рубрику «{CALM}»" and niche_step.callback == "ast:niche"
    assert "заказов в день 1.0" in niche_step.text and "Бот справится: отчёт по чек-листу" in niche_step.text
    assert "Например: «Проверю сайт»" in niche_step.text
    # читают, но не берут — а спокойная рубрика есть: совет про рубрику, а не общие слова про цену
    unhired = next_step(replace(ready, orders=0, niche=(calm, Verdict(85, 2, "отчёт", ""))))
    assert unhired.title == f"Кворки в рубрику «{CALM}»" and "заказов пока нет" in unhired.text
    assert "Например" not in unhired.text
    assert next_step(replace(ready, viewed=1, niche=(calm, Verdict(85, 2, "отчёт", "")))).title == (
        f"Кворки в рубрику «{CALM}»"
    )
    done = next_step(ready)
    assert done.title == "Всё расставлено — дело за откликами" and "заказов 1" in done.text
    # о себе не рассказал — совет в конце: со своим именем и работами письмо убедительнее
    untold = next_step(replace(ready, persona=False))
    assert untold.title == "Расскажи о себе" and untold.callback == "pers:ask"
    assert "умениях бота" in untold.text
    # советы по профилю продавца — только про Kwork: без входа туда их цифр нет
    not_kwork = replace(ready, kwork_login=False, logins=("flru",), viewed=1, orders=0)
    assert next_step(not_kwork).title == "Всё расставлено — дело за откликами"
    assert "цена первых кворков" not in next_step(not_kwork).text


def test_facts_name_the_exchanges_the_person_logged_in_to():
    lines = facts_text(Facts(logins=("mql5", "flru", "kwork"))).split("\n")
    assert lines[1] == "Входы на биржи: FL.ru, Kwork, MQL5"
    assert facts_text(Facts()).split("\n")[1] == "Входы на биржи: нет ни на одну"
    own, silent = facts_text(Facts(persona=True)).split("\n")[0], facts_text(Facts()).split("\n")[0]
    assert own == "Анкета своя: имя и умения названы"
    assert silent == "Анкета своя: пустая — отклики идут на умениях бота"
    asked = numbers_text(Facts(logins=("kwork", "flru")), "на какие биржи я вошёл?")
    assert "Входы на биржи: FL.ru, Kwork" in asked and "Кворков" not in asked


def test_the_assistant_says_when_it_knows_only_the_kworks_it_published_itself():
    """Кабинет продавца бот читает кнопкой «📥 Взять с Kwork». Без неё он знает лишь те услуги, что
    выложил сам, — и говорит об этом, а не выдаёт своё число за полное: у владельца на бирже три
    активных, а ассистент писал «1»."""
    lines = facts_text(Facts(kworks_on_exchange=1)).split("\n")
    assert lines[2].startswith("Кворков на бирже: 1 — столько бот знает сам")
    assert "📥 Взять с Kwork" in lines[2]
    assert facts_text(Facts(kworks_on_exchange=4, kworks_listed=True)).split("\n")[2] == (
        "Кворков на бирже: 4"
    )
    assert facts_text(Facts()).split("\n")[2] == "Кворков на бирже: 0"


# --- кворк в другой рубрике ---


def test_the_system_prompt_keeps_the_type_list_at_home_and_frees_it_elsewhere():
    home = system_prompt("")
    assert drafts.TYPE_ENUM in home and "<<" not in home and "Машинное обучение" in home
    away = system_prompt(CALM)
    assert drafts.TYPE_FREE in away and drafts.TYPE_ENUM not in away
    assert drafts.rubric_notes("") == "" and drafts.rubric_notes(CATEGORY_NAME) == ""
    note = drafts.rubric_notes(CALM, ["Проверить сайт на ошибки", "Составить баг-репорт"])
    assert f"рубрику «{CALM}»" in note and "— Проверить сайт на ошибки" in note


async def test_kwork_for_another_rubric_gets_a_free_type_and_the_fresh_demand():
    answer = {**ANSWER, "type": "Тестирование сайта по чек-листу"}
    engine = Scripted([answer])
    draft, problems = await drafts.draft_kwork(
        _chain(engine), PERSONA.as_text(), rubric=CALM, demand=["Проверить сайт на ошибки"]
    )
    assert problems == [] and draft.category == CALM and draft.type == "Тестирование сайта по чек-листу"
    assert f"рубрику «{CALM}»" in engine.prompts[0] and "— Проверить сайт на ошибки" in engine.prompts[0]
    assert drafts.TYPE_FREE in engine.systems[0]
    # в родной рубрике всё по-старому: тип — из списка формы
    native = replace(draft, category=CATEGORY_NAME)
    assert any("«type»" in problem for problem in kwork_problems(native, PERSONA.as_text()))
    assert kwork_problems(draft, PERSONA.as_text()) == []
    _draft, problems = await drafts.draft_kwork(
        _chain(Scripted([{**answer, "type": ""}])), PERSONA.as_text(), rubric=CALM
    )
    assert any("вид работы" in problem for problem in problems)


def test_choose_in_another_rubric_does_not_borrow_the_home_rubric_defaults():
    groups = {"attribute[3][]": {"title": "Инструмент", "type": "radio", "max": 0, "checked": [],
                                "options": [{"id": "a", "label": "Jira"}, {"id": "b", "label": "Python"},
                                            {"id": "c", "label": "Багтрекер"}]}}
    away = KworkDraft(title="Проверю сайт", description="Пришлю багтрекер с ошибками",
                      instruction="Дай адрес", category=CALM, type="Тестирование сайта")
    picked = publisher.choose(groups, away)
    assert picked == ("attribute[3][]", [{"id": "c", "label": "Багтрекер"}])  # по тексту кворка
    quiet = replace(away, description="Пришлю отчёт")
    assert publisher.choose(groups, quiet)[1] == [{"id": "a", "label": "Jira"}]  # иначе первый вариант
    home = replace(away, category=CATEGORY_NAME, languages=("Python",))
    assert publisher.choose(groups, home)[1] == [{"id": "b", "label": "Python"}]  # дома — как раньше


class FakeForm:
    """Страница формы без браузера: списки рубрик и текущие значения полей."""

    def __init__(self, parents: list[tuple[str, str]], tree: dict[str, dict[str, str]]) -> None:
        self.parents, self.tree, self.values, self.log = parents, tree, {}, []

    def _options(self, selector: str) -> dict[str, str]:
        if selector == publisher.PARENT_SELECT:
            return dict(self.parents)
        return self.tree.get(self.values.get(publisher.PARENT_SELECT), {})

    def evaluate(self, script, arg=None):
        if script == publisher.PARENT_OPTIONS_JS:
            return [{"text": text, "value": value} for text, value in self.parents]
        if script == publisher.OPTION_BY_TEXT_JS:
            selector, text = arg
            return self._options(selector).get(text)
        if script == publisher.VALUE_JS:
            return self.values.get(arg)
        if script == publisher.HAS_OPTION_JS:
            selector, value = arg
            return value in self._options(selector).values()
        if script == publisher.SET_SELECT_JS:
            selector, value = arg
            self.values[selector] = value
            if selector == publisher.PARENT_SELECT:
                self.log.append(value)
            return True
        raise AssertionError(f"не ждали такой скрипт: {script[:40]}")

    def wait_for_timeout(self, _ms: int) -> None:
        clock[0] += 0.7  # ожидание подрубрик идёт по часам формы, а не по настоящим

    def locator(self, _selector: str):
        raise RuntimeError("настоящего списка в проверке нет — рубрика ставится значением")


clock = [0.0]


def test_find_rubric_walks_parent_categories_until_the_subcategory_shows_up(monkeypatch):
    monkeypatch.setattr(publisher, "_screenshot", lambda page, name: None)
    monkeypatch.setattr(publisher.time, "monotonic", lambda: clock[0])
    publisher._rubric_parents.clear()
    parents = [("Разработка и IT", "11"), ("Дизайн", "15")]
    tree = {"11": {CATEGORY_NAME: "41"}, "15": {SLIDES: "270"}}
    form = FakeForm(parents, tree)
    assert publisher.find_rubric(form, SLIDES) == ("Дизайн", "15", "270")
    assert form.log == ["11", "15"]  # в «Разработке» её не оказалось — пошли дальше
    again = FakeForm(parents, tree)
    assert publisher.find_rubric(again, SLIDES) == ("Дизайн", "15", "270")
    assert again.log == ["15"]  # во второй раз начинают с той, что подошла
    assert publisher.find_rubric(FakeForm(parents, tree), CATEGORY_NAME) == (
        publisher.PARENT_NAME, publisher.TYPE_PARENT, publisher.CATEGORY
    )
    with pytest.raises(publisher.FormProblem, match="не нашлась подрубрика"):
        publisher.find_rubric(FakeForm(parents, tree), "Нет такой рубрики")


# --- экран ассистента ---


async def test_assistant_names_the_next_step_and_opens_the_market_panel(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    note = Note(1, "🧭 Ассистент")
    await app.cmd_assistant(note)
    text = note.answers[0]
    assert "🧭 <b>Ассистент</b>" in text and "👉 <b>Добавь примеры работ</b>" in text
    assert "Откликов отправлено всего: 0" in text
    data = callbacks(note.sheets[0])
    assert data[0] == "pf:batch" and "ast:niches" in data and "ast:chat" in data
    home = Note(1, "🏠 Главное")
    await app.cmd_home(home)
    assert "🧭 Ассистент: Добавь примеры работ" in home.answers[0] and "ast:step" in callbacks(home.sheets[0])
    labels = [button.text for row in main_menu(is_owner=True, paused=False, persona_filled=True).keyboard
              for button in row]
    assert BTN_ASSISTANT in labels and "🛒 Кворки" in labels
    await app.cb_assistant(Click(1, "ast:market"))
    assert "🛒 <b>Кворки и примеры работ</b>" in app.bot.sent[-1]


class NicheEngine(Scripted):
    """Модель, которая отвечает по смыслу запроса: оценки рубрик, идеи под рубрику и сам кворк."""

    def __init__(self) -> None:
        super().__init__([])
        self.systems: list[str] = []

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        self.systems.append(system)
        self.prompts.append(user)
        if "личный ассистент на бирже Kwork" in system:
            return json.dumps(
                {"rubrics": [
                    {"category": CALM, "fit": 85, "hours": 2, "why": "отчёт об ошибках пишется по чек-листу",
                     "idea": "Проверю сайт на ошибки"},
                    {"category": CATEGORY_NAME, "fit": 80, "hours": 4, "why": "боты — его родная тема",
                     "idea": "—"},
                ]}
            )
        if "12 РАЗНЫХ" in system:
            return json.dumps({"ideas": [f"проверка сайта №{number}" for number in range(1, 13)]})
        if drafts.TYPE_FREE in system:
            return json.dumps(
                {**ANSWER, "type": "Тестирование сайта", "title": f"Сделаю проверку сайта №{self.calls}"},
                ensure_ascii=False,
            )
        return await super().complete(system, user, timeout_sec=timeout_sec)


async def test_niches_are_ranked_against_what_the_bot_can_do_and_kworks_go_to_that_rubric(
    tmp_path, monkeypatch
):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await db.add_orders(
        [
            Order(platform="kwork", external_id=f"calm-{index}", title=f"Проверить сайт №{index}",
                  category=CALM, budget_min=2000, fetched_at=datetime.now(UTC), raw={"offers": 4 + index % 3})
            for index in range(9)
        ]
        + [
            Order(platform="kwork", external_id=f"bots-{index}", title=f"Бот №{index}",
                  category=CATEGORY_NAME, budget_min=5000, fetched_at=datetime.now(UTC),
                  raw={"offers": 60 + index})
            for index in range(12)
        ]
    )
    engine = NicheEngine()
    app.pipeline.chain.engines = [engine]
    await app.cb_assistant(Click(1, "ast:niches"))
    screen = app.bot.sent[-1]
    assert f"за {assistant.DAYS} дней" in screen
    assert screen.index(CALM) < screen.index(CATEGORY_NAME)  # спокойная рубрика — первой
    assert "бот справится на 85/100" in screen and "Сейчас твои кворки встают в рубрику" in screen
    buttons = callbacks(app.bot.markups[-1])
    niche_buttons = [data for data in buttons if data.startswith("ast:niche:")]
    assert len(niche_buttons) == 1 and len(niche_buttons[0]) <= 64  # родная рубрика — не повод звать туда
    # письмо отклика читают, а заказа нет: совет указывает на ту же рубрику, что и кнопка
    await db.kv_set("pf_drafts:1", {"sample-1": {"sent": True}})
    await db.kv_set(f"{bot_module.REPLIED_KV}:1", [["kwork", str(number)] for number in range(5)])
    home = Note(1, "🏠 Главное")
    await app.cmd_home(home)
    assert f"🧭 Ассистент: Кворки в рубрику «{CALM}»" in home.answers[0]
    advice = await app.assistant_step(1)
    assert advice.title == f"Кворки в рубрику «{CALM}»" and advice.callback == "ast:niche"

    await app.cb_assistant(Click(1, niche_buttons[0]))
    items = await db.kv_get("kwork_drafts:1", {})
    assert len(items) == 5 and "5 кворков ждут решения" in app.bot.sent[-1]
    made = [KworkDraft.from_dict(item["draft"]) for item in items.values()]
    assert {draft.category for draft in made} == {CALM}
    assert "Рубрика: Юзабилити, тесты и помощь" in app.bot.photos[0]  # на карточке видно, куда встанет
    assert len({draft.title for draft in made}) == 5
    assert sum("12 РАЗНЫХ" in system for system in engine.systems) == 1  # одна партия идей на все пять
    kwork_prompts = [user for system, user in zip(engine.systems, engine.prompts, strict=True)
                     if drafts.TYPE_FREE in system]
    assert len(kwork_prompts) == 5 and all(f"рубрику «{CALM}»" in user for user in kwork_prompts)
    assert "— Проверить сайт №" in kwork_prompts[0]  # свежие заказы рубрики — в задании модели
    assert any("Делаю пять кворков для рубрики" in text for text in app.bot.sent)
    assert not app._market_rubric  # после партии рубрика не залипает
    await app.cb_assistant(Click(1, "ast:step"))
    assert "👉 <b>Поставь кворки на биржу</b>" in app.bot.sent[-1]  # совет двинулся дальше
    for item in items.values():  # кворки рубрики поставлены на биржу
        item["sent"] = True
    await db.kv_set("kwork_drafts:1", items)
    # та же рубрика второй раз не предлагается: совет ушёл дальше, к общим цифрам откликов
    assert (await app.assistant_step(1)).title == "Отклики открывают редко"


async def test_the_advice_reaches_home_and_the_evening_summary_and_niches_stay_fresh(
    tmp_path, monkeypatch
):
    """Разбор ниш для владельца освежается сам, без кнопки — иначе строка совета в «Главном» и
    в вечерней сводке не знает про спокойную рубрику, пока владелец сам не откроет разбор."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await db.add_orders(
        [Order(platform="kwork", external_id=f"calm-{index}", title=f"Проверить сайт №{index}",
               category=CALM, budget_min=2000, fetched_at=datetime.now(UTC), raw={"offers": 4})
         for index in range(9)]
    )
    await db.kv_set("pf_drafts:1", {"sample-1": {"sent": True}})
    await db.kv_set(f"{bot_module.REPLIED_KV}:1", [["kwork", str(number)] for number in range(5)])
    engine = NicheEngine()
    app.pipeline.chain.engines = [engine]

    async def settle() -> int:
        """Дождаться фоновых задач и вернуть, сколько раз модель оценивала рубрики."""
        await asyncio.gather(*list(app._tasks))
        return sum("личный ассистент на бирже Kwork" in system for system in engine.systems)

    assert not app.niches_fresh(1)
    await app.refresh_owner_niches()
    assert await settle() == 1 and app.niches_fresh(1) and not app._niches_busy
    await app.refresh_owner_niches()  # свежий разбор пересчитывать незачем
    assert await settle() == 1
    home = Note(1, "🏠 Главное")
    await app.cmd_home(home)
    assert f"🧭 Ассистент: Кворки в рубрику «{CALM}»" in home.answers[0]
    assert f"🧭 Ассистент: Кворки в рубрику «{CALM}»" in await app.summary_text()
    app._niches[1] = (time.time() - 10**6, [], None, bot_module.NICHE_TTL_SEC)  # разбор устарел
    await app.refresh_owner_niches()
    assert await settle() == 2


async def test_assistant_never_sells_automation_to_the_owner_of_the_paid_bot(tmp_path, monkeypatch):
    """В платном боте автоматика — у подписчиков: владельцу ассистент не предлагает её ни советом,
    ни в «Главном», ни словами, которые уходят модели, когда он спрашивает."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await db.kv_set("pf_drafts:1", {"sample-1": {"sent": True}})
    await db.kv_set(f"{bot_module.REPLIED_KV}:1", [["kwork", "1"]])
    await app.stats.bump("shown", 20)
    note = Note(1, "🧭 Ассистент")
    await app.cmd_assistant(note)
    assert "👉 <b>Включи авто-режим</b>" in note.answers[0]  # в основном боте совет на месте
    app.env.payment_text = "Подписка: 500 ₽"  # та же программа — платная копия
    engine = Scripted([{"kind": "other"}])
    app.pipeline.chain.engines = [engine]
    note = Note(1, "🧭 Ассистент")
    await app.cmd_assistant(note)
    assert "👉 <b>Всё расставлено — дело за откликами</b>" in note.answers[0]
    home = Note(1, "🏠 Главное")
    await app.cmd_home(home)
    assert "Включи авто-режим" not in home.answers[0]
    await app.cb_assistant(Click(1, "ast:chat"))
    step = next_step(await app.assistant_facts(1))
    asked = Note(1, "как отправлять быстрее?")
    await app.on_text(asked)
    mode = Note(1, "какой у меня режим?")
    await app.on_text(mode)
    assert asked.answers == [f"{step.title}. {step.text}"]  # совет — посчитанный, не сочинённый
    assert mode.answers == [
        f"{assistant.NUMBERS_HEAD}\nРежим: ручной\nАвтоматика бота: недоступна в этой копии бота"
    ]
    words = ("Молния", "Авто-отклики", "Авто-выполнение", "Авто-сдача", "🤖 Авто", "Включи авто")
    for text in (*asked.answers, *mode.answers):
        assert not any(word in text for word in words), text[-300:]


async def test_answers_are_computed_and_the_model_only_names_the_kind_of_question():
    """Живая проба настоящей моделью: в свободном ответе она звала к кнопкам, которых в боте нет,
    советовала другой шаг и выдумывала («встроенной ИИ нет»). Поэтому ответ считает код: спрашивал,
    что делать, — посчитанный совет; о числах — его же цифры; остальное — честное «не знаю». Модель
    лишь называет род вопроса, и только когда его слов для этого мало."""
    facts = Facts(sent_total=29, viewed=10, orders=2)
    advice = "Поставь кворки на биржу. Придумано: 5 кворков."
    model = _chain(Scripted(["любой ответ"]))
    for question in (
        "почему меня не берут?",
        "что мне делать дальше?",
        "стоит ли включить авто-режим?",
        "кворки мои куда девать?",
        "как отправлять быстрее?",
        "авто-режим нужен?",
    ):
        assert await answer_question(model, facts, question, advice=advice) == advice
    numbers = await answer_question(model, facts, "сколько откликов отправлено и сколько просмотрели?")
    assert numbers == (
        "Твои цифры:\nОткликов отправлено всего: 29\nИз них просмотрено заказчиками: 10"
        "\nИз них оформлено заказов: 2"
    )
    assert model.engines[0].calls == 0  # ясные по словам вопросы — сразу, без модели

    # Слов мало — род называет модель, по одним словам вопроса: цифры человека ей не уходят
    model = _chain(
        Scripted(
            [
                {"kind": "advice"},
                {"kind": "numbers"},
                {"kind": "other"},
                "не по форме",
                EngineBusy("перегружена"),
            ]
        )
    )
    engine = model.engines[0]
    assert await answer_question(model, facts, "авто-режим мне надо?", advice=advice) == advice
    assert await answer_question(model, facts, "5 кворков уже на бирже?") == (
        "Твои цифры:\nКворков на бирже: 0\nКворков придумано и ждут решения: 0"
    )
    unknown = await answer_question(model, facts, "а какая у тебя модель?", advice=advice)
    assert unknown == assistant.NOT_IN_NUMBERS and BTN_HELP in unknown
    # Модель ответила не по форме или перегружена — честное «не знаю», а не её слова
    for _ in range(2):
        unknown = await answer_question(model, facts, "толку от тебя?", advice=advice)
        assert unknown == assistant.NOT_IN_NUMBERS
    assert engine.prompts == [
        "ВОПРОС\nавто-режим мне надо?",
        "ВОПРОС\n5 кворков уже на бирже?",
        "ВОПРОС\nа какая у тебя модель?",
        "ВОПРОС\nтолку от тебя?",
        "ВОПРОС\nтолку от тебя?",
    ]
    assert await answer_question(model, Facts(), "что делать?") == assistant.NOT_IN_NUMBERS  # без совета


async def test_assistant_answers_a_question_with_the_persons_own_numbers(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    engine = Scripted([{"kind": "numbers"}])
    app.pipeline.chain.engines = [engine]
    await app.cb_assistant(Click(1, "ast:chat"))
    assert "Задай вопрос" in app.bot.sent[-1]
    step = next_step(await app.assistant_facts(1))
    question = Note(1, "почему меня не берут?")
    await app.on_text(question)
    assert question.answers == [f"{step.title}. {step.text}"]  # совет — тот же, что на экране ассистента
    assert callbacks(question.sheets[0]) == ["pf:batch", "ast:stop"]  # кнопка совета — от бота
    assert 1 in app._assistant_chat
    counted = Note(1, "заказов оформлено много?")  # слова род не выдают — спрашивают модель
    await app.on_text(counted)
    assert counted.answers == [
        f"{assistant.NUMBERS_HEAD}\nИз них оформлено заказов: 0\nЗаказов прошло в ленте за неделю: 0"
    ]
    assert engine.prompts[-1] == "ВОПРОС\nзаказов оформлено много?"  # цифры человека модели не уходят
    stop = Note(1, "стоп")
    await app.on_text(stop)
    assert 1 not in app._assistant_chat and stop.answers[0].startswith("Разговор закончен")
