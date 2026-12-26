"""Три раздела бота: «🧑‍💻 Заказы в работе», «💬 Чат с заказчиком» и «📄 Стороннее ТЗ».

26 декабря 2026 владелец попросил: «сделай разделы: заказы в работе, чат с заказчиком, стороннее
тз». Оформленный заказ был одноразовым сообщением, переписки — только входящими, задание не с биржи
взять в работу было негде."""

from __future__ import annotations

import time
from pathlib import Path

from flbot.config import Env, load_config
from flbot.core.filters import FilterEngine
from flbot.core.persona import save_persona
from flbot.core.pipeline import Pipeline
from flbot.db import Database
from flbot.engine.chain import Chain
from flbot.executor.runner import brief_file
from flbot.models import Order
from flbot.platforms import kwork_cabinet as kc
from flbot.telegram import bot as bot_module
from flbot.telegram import sections
from flbot.telegram.bot import BotApp
from flbot.telegram.cabinet import WAITING_KV
from flbot.telegram.keyboards import (
    BTN_CHATS,
    BTN_INWORK,
    BTN_SIDE,
    main_menu,
    side_keyboard,
    side_start_keyboard,
)
from flbot.telegram.sections import SIDE, InWork, side_title
from tests.test_bot_parts import PERSONA
from tests.test_model_patience import settle
from tests.test_rework import ReworkEngine, said
from tests.test_tz_files import SETTINGS_PATH, TOKEN, Click, FakeBot, Note, callbacks, document

NOW = time.time()
TZ_TEXT = "Сделать выгрузку товаров\n\nиз каталога в Excel"


async def sections_app(tmp_path, monkeypatch, *, engine=None, kwork=True):
    """Основной бот: владелец (чат 1) с анкетой и входом на Kwork. Модель — заглушка: агент сразу
    сдаёт отчёт, проверяющий принимает."""
    monkeypatch.setattr(bot_module, "ROOT", tmp_path)  # папки работ и файлы ТЗ — во временную папку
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
    await save_persona(db, 1, PERSONA)
    if kwork:
        await db.kv_set("sessions:1", {"kwork": True})
    return app, db, engine


async def ordered(
    db, want_id: str, login: str, *, title="Сделать парсер товаров", price=3500.0, days=5, **extra
) -> None:
    """Заказчик оформил заказ из отклика: запись отклика и строка заказа — как их оставляет кабинет."""
    await db.add_orders([Order(platform="kwork", external_id=want_id, title=title, description="ТЗ")])
    records = await db.kv_get("offers:1", {})
    records[want_id] = {
        "state": kc.ORDERED,
        "customer": "900",
        "login": login,
        "title": title,
        "price": price,
        "days": days,
        "since": NOW - 7200,
        **extra,
    }
    await db.kv_set("offers:1", records)


async def ready_job(db, platform: str, external_id: str, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "app.py").write_text("print(1)", encoding="utf-8")
    await db.job_upsert(
        platform,
        external_id,
        status="ready",
        folder=str(folder),
        report="Сделано.",
        review={"ok": True, "summary": "готово", "issues": []},
    )


class Panel:
    """Сообщение панели, которое бот умеет удалять."""

    def __init__(self) -> None:
        self.deleted = 0

    async def delete(self) -> None:
        self.deleted += 1


def panel_answer(panels: list[Panel]):
    """answer, возвращающий «отправленное сообщение» — как настоящий aiogram."""

    async def answer(text, reply_markup=None) -> Panel:
        panels.append(Panel())
        return panels[-1]

    return answer


# --- кнопки ---


def test_sections_are_on_the_panel_and_on_the_home_screen_with_counts():
    rows = [
        [button.text for button in row]
        for row in main_menu(is_owner=False, paused=False, persona_filled=True).keyboard
    ]
    assert [BTN_INWORK, BTN_CHATS, BTN_SIDE] in rows
    board = bot_module.home_keyboard(False, waiting=1, inwork=2, side=1)
    labels = [button.text for row in board.inline_keyboard for button in row]
    assert labels[3:6] == ["🧑‍💻 Заказы в работе · 2", "💬 Чат с заказчиком · 1 ждёт", "📄 Стороннее ТЗ · 1"]
    assert callbacks(board)[3:6] == ["home:inwork", "home:chats", "home:side"]
    plain = [button.text for row in bot_module.home_keyboard(False).inline_keyboard for button in row]
    assert plain[3:6] == [BTN_INWORK, BTN_CHATS, BTN_SIDE]
    assert callbacks(side_start_keyboard()) == ["sec:side:new"]
    assert callbacks(side_keyboard()) == ["sec:side:run", "sec:side:clear", "sec:side:cancel"]


def test_side_title_is_the_first_line_without_list_marks():
    assert side_title("# Сделать сайт-визитку\nза два дня") == "Сделать сайт-визитку"
    assert side_title("- Выгрузка товаров\n\nв Excel") == "Выгрузка товаров"
    assert side_title("а" * 80) == "а" * 60 + "…"
    assert side_title("\n\n  \n") == "Стороннее ТЗ"


# --- 🧑‍💻 заказы в работе ---


async def test_inwork_lists_ordered_kwork_orders_with_stage_and_buttons(tmp_path, monkeypatch):
    app, db, _ = await sections_app(tmp_path, monkeypatch)
    try:
        await ordered(db, "1", "customer_one")
        await ordered(db, "2", "customer_two", title="Бот для бара", price=12000.0, days=10, closed=True)
        await ordered(db, "3", "customer_three", title="Просмотренный")
        records = await db.kv_get("offers:1")
        records["3"]["state"] = kc.VIEWED
        await db.kv_set("offers:1", records)
        await ready_job(db, "kwork", "1", tmp_path / "workspace" / "jobs" / "kwork-1")
        # закрытого и просмотренного здесь нет
        assert [item.key for item in await app.inwork_items(1)] == ["kwork:1"]
        text, _muted = await app.home_text(1)
        assert "🧑‍💻 Заказы в работе: 1 заказ" in text

        note = Note(1)
        await app.show_inwork(1, note.answer)
        card = note.answers[0]
        assert "🛒 <b>Сделать парсер товаров</b>" in card
        assert "💰 3 500 ₽ · 🕐 5 дней · оформлен " in card and "👤 customer_one" in card
        assert "✅ Работа готова — проверь архив и передай заказчику" in card
        buttons = callbacks(note.sheets[0])
        assert buttons[0] == "sec:talk:customer_one" and buttons[-1] == "sec:close:kwork:1"
        assert "fix:kwork:1" in buttons and "done:kwork:1" in buttons and "how:kwork:1" in buttons
        assert "deliver:kwork:1" in buttons  # заказчик известен — работу можно отправить ему в чат

        click = Click(1, "sec:talk:customer_one")
        await app.cb_section(click)
        assert click.answers == [None]
        assert app.bot.sent[-1].startswith("👤 <b>customer_one</b> · «Сделать парсер товаров»")

        # «Заказ завершён» — убрать из списка; на Kwork всё остаётся
        close = Click(1, "sec:close:kwork:1")
        await app.cb_section(close)
        assert close.answers == ["Убрал из списка — на Kwork заказ остаётся на своём месте"]
        assert (await db.kv_get("offers:1"))["1"]["closed"] is True
        assert await app.inwork_items(1) == []
        text, _muted = await app.home_text(1)
        assert "Заказы в работе" not in text
        await app.show_inwork(1, note.answer)
        assert "Заказов в работе сейчас нет" in note.answers[-1]
    finally:
        await db.close()


async def test_inwork_stage_follows_the_job_and_unstarted_offers_to_run(tmp_path, monkeypatch):
    app, db, _ = await sections_app(tmp_path, monkeypatch)
    try:
        await ordered(db, "7", "customer_seven")
        note = Note(1)
        await app.show_inwork(1, note.answer)
        assert "🛠 Работа не начата" in note.answers[0]
        assert callbacks(note.sheets[0]) == ["sec:talk:customer_seven", "run:kwork:7", "sec:close:kwork:7"]
        await ready_job(db, "kwork", "7", tmp_path / "workspace" / "jobs" / "kwork-7")
        for status, expected in (
            ("running", "⏳ Исполнитель работает"),
            ("waiting", "⏸ Ждёт модель"),
            ("review", "⚠️ Работа с замечаниями проверяющего"),
            ("failed", "❌ Работа не удалась"),
            ("done", "📦 Работа сдана — ждёт, когда заказчик примет"),
        ):
            await db.job_upsert("kwork", "7", status=status)
            text, board = await app.inwork_card(1, InWork("kwork", "7", "Бот", login="customer_seven"))
            assert expected in text, status
            buttons = callbacks(board)
            if status in ("running", "waiting"):  # идущая работа кнопок пока не даёт
                assert buttons == ["sec:talk:customer_seven", "sec:close:kwork:7"]
            elif status == "done":
                assert "fix:kwork:7" in buttons and "done:kwork:7" not in buttons
    finally:
        await db.close()


async def test_cabinet_keeps_price_deadline_and_the_moment_the_order_was_placed(tmp_path, monkeypatch):
    """Запись отклика в кабинете: оформленному заказу — цена, срок и когда его заметили; «закрыт»
    держится, пока отклик в том же состоянии, и уходит, когда состояние меняется."""
    app, db, _ = await sections_app(tmp_path, monkeypatch)
    try:
        await app.track_offers(
            1,
            [
                kc.OfferState(
                    want_id="11",
                    state=kc.ORDERED,
                    title="Бот записи",
                    price=2900.0,
                    days=3,
                    customer_id="901",
                    customer_login="barber",
                )
            ],
        )
        record = (await db.kv_get("offers:1"))["11"]
        assert record["price"] == 2900.0 and record["days"] == 3 and abs(record["since"] - time.time()) < 5
        records = await db.kv_get("offers:1")
        records["11"]["closed"] = True
        await db.kv_set("offers:1", records)
        since = record["since"]
        await app.track_offers(
            1, [kc.OfferState(want_id="11", state=kc.ORDERED, title="Бот записи", price=2900.0, days=3)]
        )
        record = (await db.kv_get("offers:1"))["11"]
        assert record["closed"] is True and record["since"] == since  # тот же заказ — время первое
        await app.track_offers(
            1, [kc.OfferState(want_id="11", state=kc.STOPPED, title="Бот записи", price=2900.0, days=3)]
        )
        record = (await db.kv_get("offers:1"))["11"]
        assert "closed" not in record and record["state"] == kc.STOPPED
    finally:
        await db.close()


# --- 💬 чат с заказчиком ---


async def test_chats_section_shows_waiting_first_then_the_rest(tmp_path, monkeypatch):
    app, db, _ = await sections_app(tmp_path, monkeypatch)
    try:
        await db.kv_set("chats:1", {"zeta": {"mid": "3"}, "alpha": {"mid": "1"}})
        await ordered(db, "5", "beta", title="Дизайн карточек")  # переписки ещё не было
        await db.kv_set(
            WAITING_KV + ":1",
            {"zeta": {"at": NOW - 7200, "reminded": 0, "mid": "3", "done": False}},
        )
        assert await app.chat_logins(1) == ["zeta", "alpha", "beta"]
        note = Note(1)
        await app.show_chats(1, note.answer)
        assert note.answers[0] == "💬 <b>Чат с заказчиком</b> — 3 переписки, ждут ответа: 1"
        assert app.bot.sent[0].startswith("👤 <b>zeta</b>\n⏳ <b>Ждёт ответа</b> — уже 2 часа")
        assert "chat:done:zeta" in callbacks(app.bot.markups[0])
        assert app.bot.sent[1].endswith("💬 Переписка есть — его последнее сообщение ответа не ждёт.")
        assert app.bot.sent[2] == (
            "👤 <b>beta</b> · «Дизайн карточек»\n💬 Переписки ещё не было — можно написать первым."
        )
        assert callbacks(app.bot.markups[2]) == ["chat:draft:beta", "chat:own:beta"]
        # прежняя кнопка «Ждут ответа», новая кнопка и текст панели ведут в один раздел
        await app.cb_home(Click(1, "home:waiting"))
        await app.cb_home(Click(1, "home:chats"))
        await app.cmd_chats(Note(1))
        heads = [text for text in app.bot.sent if text.startswith("💬 <b>Чат с заказчиком</b> — 3 переписки")]
        assert len(heads) == 2 and len(app.bot.sent) == 14
    finally:
        await db.close()


async def test_chats_section_without_login_and_without_chats(tmp_path, monkeypatch):
    app, db, _ = await sections_app(tmp_path, monkeypatch, kwork=False)
    try:
        note = Note(1)
        await app.cmd_chats(note)
        assert "Входа на Kwork у бота нет" in note.answers[0]
        await db.kv_set("sessions:1", {"kwork": True})
        await app.cmd_chats(note)
        assert "Чатов с заказчиками пока нет" in note.answers[1]
        url = note.sheets[1].inline_keyboard[0][0]
        assert url.text == "🔗 Открыть чаты на Kwork" and url.url == kc.INBOX_URL
        await db.kv_set("sessions:1", {})
        talk = Click(1, "sec:talk:customer_one")
        await app.cb_section(talk)
        assert talk.answers == ["Сначала передай вход на Kwork — панель «🌐 Биржи»"]
    finally:
        await db.close()


# --- 📄 стороннее ТЗ ---


async def test_side_tz_from_parts_and_files_to_a_finished_job(tmp_path, monkeypatch):
    app, db, engine = await sections_app(tmp_path, monkeypatch)
    try:
        note = Note(1)
        await app.cmd_side(note)
        assert "Стороннее ТЗ</b> — работа не с биржи" in note.answers[0]
        assert callbacks(note.sheets[0]) == ["sec:side:new"]
        start = Click(1, "sec:side:new")
        await app.cb_section(start)
        assert start.answers == [None] and app.side_active(1) is not None
        assert "Задания ещё нет." in app.bot.sent[-1] and "Файлов нет." in app.bot.sent[-1]
        assert callbacks(app.bot.markups[-1]) == ["sec:side:run", "sec:side:clear", "sec:side:cancel"]
        # задание — по частям, файл — документом
        await app.on_text(Note(1, "Сделать выгрузку товаров"))
        second = Note(1, "из каталога в Excel")
        await app.on_text(second)
        assert f"Сообщений: 2 · знаков: {len(TZ_TEXT)}" in second.answers[0]
        app.bot.files["d1"] = "название;цена".encode()
        with_file = Note(1, doc=document("d1", "каталог.csv"))
        await app.on_document(with_file)
        assert "📎 1 файл: каталог.csv" in with_file.answers[0] and len(app.tz.held(1)) == 1

        go = Click(1, "sec:side:run")
        await app.cb_section(go)
        assert go.answers == ["Беру задание в работу…"]
        await settle(app)
        jobs = await db.jobs_with_status("ready")
        assert len(jobs) == 1
        job = jobs[0]
        key = f"{SIDE}:{job['external_id']}"
        assert job["platform"] == SIDE and len(job["external_id"]) == 8
        row = await db.get_order_full(SIDE, job["external_id"])
        assert row["status"] == "taken" and row["title"] == "Сделать выгрузку товаров"
        assert row["description"] == TZ_TEXT
        folder = Path(job["folder"])
        assert folder.name == f"side-{job['external_id']}"
        assert (folder / "input" / "каталог.csv").read_bytes() == "название;цена".encode()
        assert app.tz.held(1) == []  # файл переехал из ожидания к заказу
        brief = (folder / "brief.md").read_text(encoding="utf-8")
        assert "Биржа: нет — стороннее ТЗ (заказ не с биржи)" in brief and TZ_TEXT in brief
        assert "из каталога в Excel" in engine.briefs[0] and "— input/каталог.csv" in engine.briefs[0]
        assert (await db.kv_items("side:"))[f"side:{job['external_id']}"]["chat"] == 1
        assert app.side_active(1) is None
        assert app.bot.documents == ["📁 Файлы работы: Сделать выгрузку товаров"]
        result = said(app, "✅ <b>Работа готова</b>")
        assert "«Сделать выгрузку товаров»" in result and "передай заказчику так, как договорились" in result
        assert "чате Kwork" not in result and "на Kwork" not in result  # сдача — не по шагам биржи
        buttons = callbacks(app.bot.markups[-1])
        assert "deliver:" not in " ".join(buttons) and f"done:{key}" in buttons
        # стороннее задание — в «Заказах в работе» и в своём разделе, без чата и без «завершён»
        items = await app.inwork_items(1)
        assert [item.platform for item in items] == [SIDE]
        card, board = await app.inwork_card(1, items[0])
        assert "✅ Работа готова" in card and "Стороннее ТЗ · принесено " in card
        assert not str(board.inline_keyboard[0][0].callback_data).startswith("sec:")
        side = Note(1)
        await app.cmd_side(side)
        assert "Твоих заданий в работе: 1 — карточки ниже." in side.answers[0]
        assert app.bot.sent[-1] == card
        text, _muted = await app.home_text(1)
        assert "🧑‍💻 Заказы в работе: 1 заказ" in text
        assert await db.pending_orders() == []  # скан не принимает задание за заказ с биржи
        # как передать — без шагов биржи; сдача снимает задание из «в работе»
        await app.cb_job(Click(1, f"how:{key}"))
        assert app.bot.sent[-1].startswith(
            "📦 <b>Как передать стороннюю работу</b> — «Сделать выгрузку товаров»"
        )
        assert callbacks(app.bot.markups[-1]) == [f"fix:{key}", f"done:{key}", f"how:{key}", f"zip:{key}"]
        await app.cb_job(Click(1, f"done:{key}"))
        assert (await db.get_order_full(SIDE, job["external_id"]))["status"] == "done"
        assert await app.inwork_items(1) == []
    finally:
        await db.close()


async def test_side_tz_guards_text_length_slots_and_cancel(tmp_path, monkeypatch):
    app, db, _ = await sections_app(tmp_path, monkeypatch)
    try:
        await app.cb_section(Click(1, "sec:side:new"))
        empty = Click(1, "sec:side:run")
        await app.cb_section(empty)
        assert empty.answers[0].startswith("Сначала пришли задание текстом")
        await app.on_text(Note(1, "Сделай"))
        short = Click(1, "sec:side:run")
        await app.cb_section(short)
        assert short.answers[0].startswith("Задание слишком короткое")
        await app.on_text(Note(1, "выгрузку из каталога в таблицу"))
        app.config.auto.max_jobs = 1
        await ready_job(db, "kwork", "9", tmp_path / "workspace" / "jobs" / "kwork-9")
        await db.job_upsert("kwork", "9", status="running")
        busy = Click(1, "sec:side:run")
        await app.cb_section(busy)
        assert busy.answers[0] == "Заняты все слоты работ (1) — дождитесь окончания"
        assert not await db.kv_items("side:")  # ничего не запущено, черновик на месте
        assert len(app.side_active(1)["texts"]) == 2
        app.bot.files["d2"] = b"x"
        app.bot.files["d3"] = b"y"
        await app.on_document(Note(1, doc=document("d2", "файл.txt")))
        await app.on_document(Note(1, doc=document("d3", "ещё.txt")))
        assert len(app.tz.held(1)) == 2
        clear = Click(1, "sec:side:clear")
        await app.cb_section(clear)
        assert clear.answers == ["Очистил — можно начать заново"]
        draft = app.side_active(1)
        assert draft["texts"] == [] and draft["files"] == [] and app.tz.held(1) == []
        await app.on_document(Note(1, doc=document("d2", "файл.txt")))
        stop = Note(1, "стоп")
        await app.on_text(stop)
        assert stop.answers[0] == "Отменил — задание и файлы не сохранены."
        assert app.side_active(1) is None and app.tz.held(1) == []
        cancel = Click(1, "sec:side:cancel")
        await app.cb_section(cancel)
        assert cancel.answers == ["Черновика уже нет"]
        await app.cb_section(Click(1, "sec:side:new"))
        await app.on_document(Note(1, doc=document("d2", "файл.txt")))
        panel = Click(1, "sec:side:cancel")
        await app.cb_section(panel)
        assert panel.answers == ["Отменил — ничего не запущено"]
        assert app.bot.sent[-1] == "📄 Стороннее ТЗ отменил — задание и файлы не сохранены."
        assert app.tz.held(1) == []
        # слово «стоп» без черновика — обычное «не понял», а не отмена чужого режима
        stray = Note(1, "стоп")
        await app.on_text(stray)
        assert "Не понял" in stray.answers[0]
    finally:
        await db.close()


async def test_side_draft_does_not_steal_text_from_other_modes_and_expires(tmp_path, monkeypatch):
    app, db, _ = await sections_app(tmp_path, monkeypatch)
    try:
        await app.cb_section(Click(1, "sec:side:new"))
        app._tz_mode[1] = ("kwork", "1", time.time())  # правка ТЗ открыта позже — текст идёт туда
        await db.add_orders([Order(platform="kwork", external_id="1", title="Заказ")])
        await app.on_text(Note(1, "Текст для правки ТЗ"))
        assert app.side_active(1)["texts"] == []
        assert (await app.tz.get(1, "kwork", "1")).text == "Текст для правки ТЗ"
        await app.cb_tz_done(Click(1, "tzdone:kwork:1"))
        await app.on_text(Note(1, "А это — в стороннее ТЗ"))
        assert app.side_active(1)["texts"] == ["А это — в стороннее ТЗ"]
        # новый черновик гасит остальные текстовые режимы
        app.wizard[1] = [0, None]
        app._assistant_chat.add(1)
        await app.cb_section(Click(1, "sec:side:new"))
        assert 1 not in app.wizard and 1 not in app._assistant_chat
        app.bot.files["d4"] = b"z"
        await app.on_document(Note(1, doc=document("d4", "данные.txt")))
        assert len(app.tz.held(1)) == 1
        app._side[1]["at"] = time.time() - sections.SIDE_TTL_SEC - 1  # человек пропал
        assert app.side_active(1) is None and app.tz.held(1) == []
        # файл без черновика — общим порядком, в ожидание
        late = Note(1, doc=document("d4", "данные.txt"))
        await app.on_document(late)
        assert "получил и убрал в ожидание" in late.answers[0]
    finally:
        await db.close()


async def test_side_draft_survives_a_restart_and_its_saving_expires_with_it(tmp_path, monkeypatch):
    """Бот перезапускается каждые несколько часов: текст и файлы, которые человек собрал к этому
    моменту, возвращаются после перезапуска; погас черновик — ушло и сохранение."""
    text = "Сделать выгрузку товаров из каталога в Excel"
    app, db, _ = await sections_app(tmp_path, monkeypatch)
    try:
        await app.cb_section(Click(1, "sec:side:new"))
        await app.on_text(Note(1, text))
        app.bot.files["d5"] = b"q"
        await app.on_document(Note(1, doc=document("d5", "каталог.csv")))
        saved = await db.kv_get("side_draft:1")
        assert saved["texts"] == [text] and saved["files"] == ["каталог.csv"]
    finally:
        await db.close()
    again, db2, _ = await sections_app(tmp_path, monkeypatch)  # новый процесс, та же база и файлы
    try:
        note = Note(1)
        await again.cmd_side(note)  # раздел открывается в тот же черновик
        assert f"Сообщений: 1 · знаков: {len(text)}" in note.answers[0]
        assert "📎 1 файл: каталог.csv" in note.answers[0]
        await again.on_text(Note(1, "и прислать сегодня"))
        await again.cb_section(Click(1, "sec:side:cancel"))
        assert await db2.kv_get("side_draft:1") is None and again.tz.held(1) == []
        # погас черновик — сохранение ушло вместе с ним
        await again.cb_section(Click(1, "sec:side:new"))
        again._side[1]["at"] = time.time() - sections.SIDE_TTL_SEC - 1
        assert await again.side_live(1) is None
        assert await db2.kv_get("side_draft:1") is None
    finally:
        await db2.close()


async def test_side_panel_is_replaced_and_side_jobs_stay_with_their_owner(tmp_path, monkeypatch):
    app, db, _ = await sections_app(tmp_path, monkeypatch)
    try:
        await app.cb_section(Click(1, "sec:side:new"))
        panels: list[Panel] = []
        answer = panel_answer(panels)
        await app.show_side_draft(1, answer)
        await app.show_side_draft(1, answer)
        assert [panel.deleted for panel in panels] == [1, 0]  # прежняя панель убрана, новая на месте
        # чужое стороннее задание в «Заказах в работе» не показывается
        order = Order(platform=SIDE, external_id="abcd1234", title="Чужое", description="Чужой проект")
        await db.add_own_order(order, status=sections.SIDE_STATUS)
        await db.kv_set("side:abcd1234", {"chat": 5, "at": NOW})
        assert await app.inwork_items(1) == [] and len(await app.inwork_items(5)) == 1
        # в «🛠 Работы» чужое стороннее задание не показывается: его видят принёсший и владелец бота
        await ready_job(db, SIDE, "abcd1234", tmp_path / "workspace" / "jobs" / "side-abcd1234")
        jobs = await db.jobs_recent()
        assert [await app.job_listed(job, whom) for whom in (1, 2, 5) for job in jobs] == [
            True,
            False,
            True,
        ]
        other = Note(2)
        await app.show_jobs(2, other.answer)
        assert "Стороннее ТЗ»" in other.answers[0]
        await app.show_jobs(5, other.answer)
        assert other.answers[1].startswith("✅ <b>Чужое</b>")
        row = await db.get_order_full(SIDE, "abcd1234")
        assert row["status"] == sections.SIDE_STATUS and row["title"] == "Чужое"
        assert "Биржа: нет — стороннее ТЗ (заказ не с биржи)" in brief_file(order)
        exchange = Order(platform="kwork", external_id="1", title="T", description="D")
        assert "Биржа: kwork" in brief_file(exchange)
    finally:
        await db.close()
