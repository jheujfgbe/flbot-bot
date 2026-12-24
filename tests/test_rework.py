"""Доработка готовой работы своими словами: «🔧 Доработать» открывает панель правок, человек пишет,
что изменить (текстом, несколькими сообщениями, файлами), и работа правится в той же папке —
проверяющий сверяет каждую правку. Доступна и после «✅ Сдано заказчику».

До 24 декабря 2026 кнопка перезапускала работу вслепую — с одними замечаниями проверяющего, а если
он работу принял, то и вовсе без указаний; своими словами сказать «что исправить» было негде."""

from __future__ import annotations

import json
from pathlib import Path

from flbot.config import Env, load_config
from flbot.core.filters import FilterEngine
from flbot.core.persona import save_persona
from flbot.core.pipeline import Pipeline
from flbot.db import Database
from flbot.engine.chain import Chain
from flbot.executor.runner import (
    AGENT_REWORK_RULE,
    ISSUES_HEAD,
    NOTES_HEAD,
    REFERENCE_HEAD,
    REVIEW_REWORK_HEAD,
    REWORK_HEAD,
    JobRunner,
    fake_message,
)
from flbot.platforms import kwork_cabinet as kc
from flbot.telegram import bot as bot_module
from flbot.telegram.access import APPROVED, USERS_KEY
from flbot.telegram.bot import BotApp, job_wait_key
from flbot.telegram.keyboards import rework_keyboard
from tests.test_bot_parts import PERSONA, StubEngine, _order
from tests.test_model_patience import FlakyEngine, no_waiting, record_retries, settle
from tests.test_tz_files import SETTINGS_PATH, TOKEN, Click, FakeBot, Note, callbacks, document

REVIEW_OK = '{"ok": true, "summary": "Правки внесены", "issues": []}'
REVIEW_ISSUES = (
    '{"ok": false, "summary": "Кнопка осталась серой", "issues": ["Правка 1 не сделана: кнопка не синяя"]}'
)


class ReworkEngine(StubEngine):
    """Модель без сети: агент сразу сдаёт отчёт, проверяющий отвечает по сценарию (последний — повторно)."""

    def __init__(self, reviews: tuple[str, ...] = (REVIEW_OK,)) -> None:
        super().__init__(None)
        self.reviews = list(reviews)
        self.briefs: list[str] = []  # задание агенту в каждый круг
        self.systems: list[str] = []  # системная инструкция агента в каждый круг
        self.review_systems: list[str] = []  # системная инструкция проверяющего в каждый круг
        self.asked: list[str] = []  # вопросы проверяющему

    async def chat(self, messages, tools=None):
        self.calls += 1
        if tools is None:  # проверяющий: тот же метод у движка, но без инструментов
            self.review_systems.append(messages[0]["content"])
            self.asked.append(messages[-1]["content"])
            return fake_message(self.reviews[min(len(self.asked), len(self.reviews)) - 1])
        self.systems.append(messages[0]["content"])
        self.briefs.append(messages[1]["content"])
        return fake_message("Поправил: кнопка синяя.")


def said(app, prefix: str) -> str:
    """Первое сообщение бота с таким началом."""
    return next(text for text in app.bot.sent if text.startswith(prefix))


async def job_app(
    tmp_path, monkeypatch, engine=None, *, status: str = "ready", login: bool = False, issues=()
) -> tuple[BotApp, Database, object]:
    """Основной бот: владелец (чат 1) с анкетой, заказ и работа в папке. login — вход на Kwork и
    отклик, из которого заказчик оформил заказ (работу можно отправить ему в чат)."""
    monkeypatch.setattr(bot_module, "ROOT", tmp_path)
    db = await Database.open(tmp_path / "bot.db")
    engine = engine or ReworkEngine()
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    config = load_config(SETTINGS_PATH)
    app = BotApp(
        Env(telegram_bot_token=TOKEN), config, db, Pipeline(db, FilterEngine(config.filters), chain)
    )
    app.bot = FakeBot()
    app.owner_id = 1
    await db.add_orders([_order()])
    await save_persona(db, 1, PERSONA)
    folder = tmp_path / "workspace" / "jobs" / "kwork-1"
    (folder / bot_module.INPUT_DIR).mkdir(parents=True)
    (folder / "app.py").write_text("print(1)", encoding="utf-8")
    await db.job_upsert(
        "kwork",
        "1",
        status=status,
        folder=str(folder),
        report="Сделано.",
        review={"ok": not issues, "summary": "готово", "issues": list(issues)},
    )
    if login:
        await db.kv_set("sessions:1", {"kwork": True})
        await db.kv_set(
            "offers:1",
            {
                "1": {
                    "state": kc.ORDERED,
                    "login": "customer_one",
                    "title": "Сделать парсер товаров",
                    "customer": "900",
                }
            },
        )
    return app, db, engine


async def test_fix_opens_a_panel_instead_of_a_blind_second_round(tmp_path, monkeypatch):
    engine = ReworkEngine()
    app, db, _ = await job_app(tmp_path, monkeypatch, engine)
    try:
        click = Click(1, "fix:kwork:1")
        await app.cb_job(click)
        assert click.answers == [None]
        assert (await db.job_get("kwork", "1"))["status"] == "ready" and engine.calls == 0
        panel = app.bot.sent[-1]
        assert "🔧 <b>Доработка</b> — «" in panel and "Работа: готова, ждёт проверки." in panel
        assert "Твои правки</b> — пока пусто" in panel and "пройдусь по ТЗ ещё раз" in panel
        assert "прежняя версия останется у тебя в чате" in panel
        assert callbacks(app.bot.markups[-1]) == ["fixgo:kwork:1", "fixcancel:kwork:1"]

        # правки — несколькими сообщениями, файл — сюда же
        first = Note(1, "Сделай кнопку синей")
        await app.on_text(first)
        assert "1. Сделай кнопку синей" in first.answers[0]
        await app.on_text(Note(1, "И убери баннер сверху"))
        app.bot.files["d1"] = "новый текст".encode()
        with_file = Note(1, doc=document("d1", "правки.txt"))
        await app.on_document(with_file)
        assert "2. И убери баннер сверху" in with_file.answers[0]
        assert "Файлы с правками: правки.txt" in with_file.answers[0]
        assert callbacks(with_file.sheets[-1]) == [
            "fixgo:kwork:1",
            "fixclear:kwork:1",
            "fixcancel:kwork:1",
        ]

        go = Click(1, "fixgo:kwork:1")
        await app.cb_rework(go)
        assert go.answers == ["Дорабатываю…"] and app.rework_active(1) is None
        await settle(app)
        job = await db.job_get("kwork", "1")
        assert job["status"] == "ready" and job["report"] == "Поправил: кнопка синяя."
        start = said(app, "🔧 Доработываю")
        assert "правок: 2" in start and "замечания проверяющего" not in start
        result = app.bot.sent[-2]
        assert "✅ <b>Доработал — работа готова</b>" in result and "🔧 Правок в списке: 3" in result
        assert "«🔧 Доработать»: напишешь правки своими словами" in result
        assert "how:kwork:1" in callbacks(app.bot.markups[-1])
        # агент и проверяющий получили правки; работа правлена в той же папке, файл — в input/
        # правки — первыми: прочитав сначала ТЗ, живая модель правила работу назад к нему (24.12)
        brief = engine.briefs[0]
        assert brief.startswith(REWORK_HEAD)
        assert NOTES_HEAD in brief and REFERENCE_HEAD in brief
        assert brief.index("— Сделай кнопку синей") < brief.index(REFERENCE_HEAD)
        assert "— Сделай кнопку синей" in brief and "— И убери баннер сверху" in brief
        assert "правки.txt" in brief and "— input/правки.txt" in brief
        assert "каждая правка выполнена" in engine.asked[0]
        assert engine.asked[0].startswith(REVIEW_REWORK_HEAD)  # правки — и проверяющему первыми
        assert "— Сделай кнопку синей" in engine.asked[0]
        assert "главнее ТЗ" in engine.review_systems[0]  # и в его системной инструкции
        folder = Path(job["folder"])
        assert (folder / "app.py").is_file()  # та же папка: работа не с нуля
        assert (folder / "input" / "правки.txt").read_bytes() == "новый текст".encode()
    finally:
        await db.close()


async def test_work_without_remarks_is_reworked_by_the_tz_and_the_reviewers_issues(tmp_path, monkeypatch):
    engine = ReworkEngine()
    app, db, _ = await job_app(tmp_path, monkeypatch, engine, status="review", issues=["Нет README"])
    try:
        await app.cb_job(Click(1, "fix:kwork:1"))
        panel = app.bot.sent[-1]
        assert "Замечания проверяющего</b>" in panel and "— Нет README" in panel
        assert "исправлю только замечания проверяющего" in panel
        await app.cb_rework(Click(1, "fixgo:kwork:1"))
        assert "и замечания проверяющего" in said(app, "🔧 Доработываю")
        await settle(app)
        brief = engine.briefs[0]
        assert "пройди по ТЗ ещё раз" in brief and "— Нет README" in brief
        assert not brief.startswith(REWORK_HEAD)  # правок нет — ТЗ остаётся заданием
        result = app.bot.sent[-2]
        assert "<b>Доработал — работа готова</b>" in result and "Правок в списке" not in result
    finally:
        await db.close()


async def test_an_ignored_note_comes_back_as_an_issue_and_the_agent_hears_of_it_again(tmp_path):
    engine = ReworkEngine((REVIEW_ISSUES, REVIEW_OK))
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    runner = JobRunner(chain, _order(), tmp_path / "job")
    report, review = await runner.execute(notes=["Кнопка — синяя"])
    assert runner.rounds == 2 and review["ok"] and report == "Поправил: кнопка синяя."
    assert len(engine.briefs) == 2 and all("— Кнопка — синяя" in brief for brief in engine.briefs)
    assert ISSUES_HEAD in engine.briefs[1] and "Правка 1 не сделана" in engine.briefs[1]
    assert all("каждая правка выполнена" in asked for asked in engine.asked)
    assert all("— Кнопка — синяя" in asked for asked in engine.asked)
    # «правка противоречит ТЗ — правильно по правке» проверяющему сказано и в инструкции, и в вопросе
    assert len(engine.review_systems) == 2 and all("главнее ТЗ" in it for it in engine.review_systems)
    assert len(engine.systems) == 2 and all("главнее ТЗ" in system for system in engine.systems)
    # обычная работа — без слова о доработке
    plain = ReworkEngine()
    chain.engines = [plain]
    await JobRunner(chain, _order(), tmp_path / "job").execute()
    assert NOTES_HEAD not in plain.briefs[0] and "каждая правка" not in plain.asked[0]
    assert "главнее ТЗ" not in plain.asked[0] + plain.review_systems[0]
    assert AGENT_REWORK_RULE not in plain.systems[0]


async def test_reworked_work_can_be_sent_to_the_customer_again_even_after_done(tmp_path, monkeypatch):
    engine = ReworkEngine()
    app, db, _ = await job_app(tmp_path, monkeypatch, engine, status="done", login=True)
    try:
        await db.kv_set("delivered:1", {"kwork:1": 123.0})
        await db.set_order_status("kwork", "1", "done", taken=True)
        assert not await app.deliverable(1, "kwork:1")
        await app.cb_job(Click(1, "fix:kwork:1"))
        assert "Работа: сдана заказчику." in app.bot.sent[-1]
        await app.on_text(Note(1, "Заказчик просит заменить логотип"))
        await app.cb_rework(Click(1, "fixgo:kwork:1"))
        await settle(app)
        assert (await db.job_get("kwork", "1"))["status"] == "ready"
        assert await app.deliverable(1, "kwork:1")  # кнопка отправки вернулась
        assert "«📤 Отправить заказчику в чат Kwork»" in app.bot.sent[-2]
        assert "deliver:kwork:1" in callbacks(app.bot.markups[-1])
        assert "— Заказчик просит заменить логотип" in engine.briefs[0]
    finally:
        await db.close()


async def test_rework_survives_waiting_for_the_model_with_its_notes(tmp_path, monkeypatch):
    no_waiting(monkeypatch)
    app, db, _ = await job_app(tmp_path, monkeypatch, FlakyEngine(None))
    try:
        retries = record_retries(monkeypatch, app)
        await app.cb_job(Click(1, "fix:kwork:1"))
        await app.on_text(Note(1, "Добавь README"))
        await app.cb_rework(Click(1, "fixgo:kwork:1"))
        await settle(app)
        job = await db.job_get("kwork", "1")
        assert job["status"] == "waiting" and retries == [("kwork:1", bot_module.JOB_RETRY_STEPS[0])]
        record = await db.kv_get(job_wait_key("kwork:1"))
        assert record["notes"] == ["Добавь README"] and record["auto"] is False and record["requester"] == 1

        alive = ReworkEngine()  # модель ожила: работа продолжается сама — с теми же правками
        chain = app.pipeline.chain
        # пауза после перегрузки прошла
        chain.engines, chain._down_until, chain._down_kind = [alive], None, None
        await app.resume_waiting_job("kwork:1", announce=False)
        await settle(app)
        assert (await db.job_get("kwork", "1"))["status"] == "ready"
        assert "— Добавь README" in alive.briefs[-1]
        assert "Доработал — работа готова" in "".join(app.bot.sent)
    finally:
        await db.close()


async def test_panel_can_be_cleared_closed_and_expires(tmp_path, monkeypatch):
    engine = ReworkEngine()
    app, db, _ = await job_app(tmp_path, monkeypatch, engine)
    try:
        await app.cb_job(Click(1, "fix:kwork:1"))
        await app.on_text(Note(1, "Первая правка"))
        clear = Click(1, "fixclear:kwork:1")
        await app.cb_rework(clear)
        assert clear.answers == ["Список правок очистил"] and "пока пусто" in app.bot.sent[-1]
        assert callbacks(app.bot.markups[-1]) == ["fixgo:kwork:1", "fixcancel:kwork:1"]
        cancel = Click(1, "fixcancel:kwork:1")
        await app.cb_rework(cancel)
        assert app.rework_active(1) is None and "не запускалась" in app.bot.sent[-1]
        # кнопка закрытой панели — честный отказ, а не запуск
        stale = Click(1, "fixgo:kwork:1")
        await app.cb_rework(stale)
        assert stale.answers[0].startswith("Панель правок уже закрыта")
        # «стоп» текстом закрывает панель
        await app.cb_job(Click(1, "fix:kwork:1"))
        stop = Note(1, "стоп")
        await app.on_text(stop)
        assert app.rework_active(1) is None and "ничего не запускал" in stop.answers[0]
        # пропал на полчаса — панель погасла, следующий текст не станет правкой
        await app.cb_job(Click(1, "fix:kwork:1"))
        app._rework[1].stamp -= bot_module.EDIT_TTL_SEC + 1
        assert app.rework_active(1) is None
        lost = Note(1, "забыл про панель")
        await app.on_text(lost)
        assert app.rework_active(1) is None and "Не понял" in lost.answers[0]
        assert (await db.job_get("kwork", "1"))["status"] == "ready" and engine.calls == 0
    finally:
        await db.close()


async def test_too_many_remarks_are_stopped_by_a_button_not_silently_dropped(tmp_path, monkeypatch):
    engine = ReworkEngine()
    app, db, _ = await job_app(tmp_path, monkeypatch, engine)
    try:
        await app.cb_job(Click(1, "fix:kwork:1"))
        for index in range(bot_module.REWORK_MAX_ITEMS):
            await app.on_text(Note(1, f"правка {index}"))
        extra = Note(1, "ещё одна")
        await app.on_text(extra)
        assert "Правок уже много" in extra.answers[0]
        assert len(app.rework_active(1).notes) == bot_module.REWORK_MAX_ITEMS
        empty = Note(1, "   ")
        await app.on_text(empty)
        assert "Правка пустая" in empty.answers[0]
    finally:
        await db.close()


async def test_rework_refuses_while_the_job_is_still_being_done_or_has_no_folder(tmp_path, monkeypatch):
    engine = ReworkEngine()
    app, db, _ = await job_app(tmp_path, monkeypatch, engine, status="waiting")
    try:
        click = Click(1, "fix:kwork:1")
        await app.cb_job(click)
        assert "ещё делается" in click.answers[0] and app.rework_active(1) is None
        # панель открыли, а работу за это время запустили снова
        await db.job_upsert("kwork", "1", status="ready")
        await app.cb_job(Click(1, "fix:kwork:1"))
        await db.job_upsert("kwork", "1", status="running")
        again = Click(1, "fixgo:kwork:1")
        await app.cb_rework(again)
        assert again.answers == ["Этот заказ уже в работе"] and app.rework_active(1) is not None
        await app.cb_rework(Click(1, "fixcancel:kwork:1"))  # панель остаётся, пока её не закроют
        # работы с папкой нет — править нечего
        await db.add_orders([_order(external_id="2", title="Другой заказ")])
        await db.job_upsert("kwork", "2", status="failed")
        no_folder = Click(1, "fix:kwork:2")
        await app.cb_job(no_folder)
        assert no_folder.answers == ["Папка работы не найдена"] and app.rework_active(1) is None
        assert engine.calls == 0
    finally:
        await db.close()


async def test_rework_works_for_a_subscriber_of_the_paid_bot_and_its_owner(tmp_path, monkeypatch):
    engine = ReworkEngine()
    app, db, _ = await job_app(tmp_path, monkeypatch, engine)
    try:
        app.env = Env(telegram_bot_token=TOKEN, payment_text="Подписка: 500 ₽")
        assert app.paid and not await app.automation_for(1)
        await db.kv_set(USERS_KEY, {"5": {"status": APPROVED}})
        assert await app.automation_for(5)
        for who, note in ((1, "Поправь вывод в консоль"), (5, "Сделай отчёт короче")):
            await app.cb_job(Click(who, "fix:kwork:1"))
            assert "🔧 <b>Доработка</b>" in app.bot.sent[-1]
            await app.on_text(Note(who, note))
            await app.cb_rework(Click(who, "fixgo:kwork:1"))
            await settle(app)
            assert (await db.job_get("kwork", "1"))["status"] == "ready"
            assert f"— {note}" in engine.briefs[-1]
    finally:
        await db.close()


async def test_long_lists_stay_inside_one_telegram_message(tmp_path, monkeypatch):
    """Список правок и замечаний не ограничен по длине, сообщение — 4096 знаков: не влезшее
    остаётся за кадром с честным «и ещё N», иначе человек не узнает о готовой работе вовсе."""
    long_issues = json.dumps(
        {"ok": False, "summary": "Много замечаний", "issues": ["<&>" * 400] * 10}, ensure_ascii=False
    )
    engine = ReworkEngine((long_issues,))
    app, db, _ = await job_app(tmp_path, monkeypatch, engine, status="review", issues=["<&>" * 300] * 10)
    try:
        await app.cb_job(Click(1, "fix:kwork:1"))
        assert len(app.bot.sent[-1]) <= 4096 and "Замечания проверяющего" in app.bot.sent[-1]
        # знаки, которые при экранировании вырастают вшестеро: сам текст короткий, сообщение — нет
        for index in range(bot_module.REWORK_MAX_ITEMS):
            note = Note(1, f'&"{index} ' * 75)
            await app.on_text(note)
            assert len(note.answers[0]) <= 4096
        panel = note.answers[0]
        assert f"Твои правки</b> — {bot_module.REWORK_MAX_ITEMS}:" in panel
        assert "и ещё" in panel and "все уйдут исполнителю целиком" in panel
        await app.cb_rework(Click(1, "fixgo:kwork:1"))
        await settle(app)
        assert (await db.job_get("kwork", "1"))["status"] == "review"
        result = app.bot.sent[-2]
        assert "Замечания" in result and "и ещё" in result and len(result) <= 4096
        # исполнителю же уходит весь список
        assert all(f"— &\"{index} " in engine.briefs[0] for index in range(bot_module.REWORK_MAX_ITEMS))
    finally:
        await db.close()


def test_rework_buttons_fit_the_telegram_limit():
    markup = rework_keyboard("freelancer:" + "a" * 60, noted=True)
    assert callbacks(markup) == [
        "fixgo:freelancer:~" + "a" * 24,
        "fixclear:freelancer:~" + "a" * 24,
        "fixcancel:freelancer:~" + "a" * 24,
    ]
