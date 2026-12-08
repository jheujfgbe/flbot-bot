"""Авто-режим — личный у каждого: режим и переключатели хранятся по людям, «Молния» и
«Авто-отклики» отправляют отклики сами (без «отправь первый руками»), а работу бот берёт
только после ушедшего отклика и только для того, кто откликнулся."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from flbot.core.persona import save_persona
from flbot.db import Database
from flbot.platforms.browser import SendResult
from flbot.telegram import bot as bot_module
from flbot.telegram.keyboards import BTN_MODE, main_menu
from tests.test_bot_parts import GOOD_PARTS, GOOD_REPLY, PERSONA, _order, stub_chain
from tests.test_live_orders import message
from tests.test_sessions_transfer import FakeCallback, callbacks, make_app
from tests.test_speed_lightning import REPLY, best, drained
from tests.test_subscription import assert_well_formed
from tests.test_user_drafts import MINE, OWNER, USER, Named, approve, build, passed_order

LIMIT = 20  # авто-откликов в сутки на человека — из config/settings.yaml


def exchange(window: float = 5.0) -> SimpleNamespace:
    """Биржи только что прочитаны: заказ, замеченный сейчас, годится для автоотправки."""
    return SimpleNamespace(statuses={}, fetched={"kwork"}, fresh_window=lambda platform: window)


def stub_sending(app, monkeypatch, answer: str = "ок") -> list[tuple[int, str, str]]:
    """Вместо настоящей формы Kwork — запись, кому и по какому заказу ушёл бы отклик."""
    sent: list[tuple[int, str, str]] = []

    async def send(chat_id, order, text):
        sent.append((chat_id, order.external_id, text))
        return SendResult(True, answer)

    monkeypatch.setattr(app, "send_offer", send)
    return sent


def no_pacing(monkeypatch) -> None:
    """Автоотправки идут не очередью, а с паузой как у человека — в тесте она не нужна."""
    monkeypatch.setattr(bot_module, "AUTO_GAP", 0)
    monkeypatch.setattr(bot_module, "AUTO_JITTER", 0)


async def kept(db, item, chat_id: int = OWNER) -> None:
    """Заказ в базе с черновиком и оценкой под анкету этого человека — как после круга скана."""
    platform, external_id = item.order.platform, item.order.external_id
    await db.add_orders([item.order])
    await db.save_decision(platform, external_id, passed=True, decision=item.to_dict())
    await db.save_proposal(
        platform,
        external_id,
        item.assessment.proposal,
        persona_key=str(chat_id),
        decision=item.assessment.to_dict(),
    )


async def owner_app(db, tmp_path, *, switches=("auto_replies",)) -> object:
    """Основной бот: владелец в режиме «Авто» с заданными переключателями, вход на Kwork есть."""
    app = make_app(db)
    app.owner_id = OWNER
    app.config.mode = "auto"
    for name in ("auto_replies", "auto_jobs", "lightning"):
        setattr(app.config.auto, name, name in switches)
    await db.kv_set(f"sessions:{OWNER}", {"kwork": True})
    app.bot.chats: list[int] = []
    original = app.bot.send_message

    async def send_message(chat_id, text, reply_markup=None):
        app.bot.chats.append(chat_id)
        await original(chat_id, text, reply_markup=reply_markup)

    app.bot.send_message = send_message
    return app


# --- что бот отправляет сам ---


async def test_auto_replies_go_by_themselves_and_only_in_auto_mode(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        app.registry = exchange()
        plain = best(offers=40)  # «Молнии» не годится: конкурентов много
        app.config.mode = "manual"
        assert await app.auto_act(OWNER, plain) is None  # ручной режим: заказ придёт карточкой

        app.config.mode = "auto"
        assert await app.auto_act(OWNER, plain) == "auto_replies"
        # стоящий в очереди ещё не отправлен: прежний авто-режим списывал лимит за один показ
        assert app.replies_left(OWNER, "kwork") == app.config.auto.max_daily_replies
        app._queued.clear()
        weak = best("3", offers=40, fit=5)  # соответствие анкете ниже порога
        unclear = best("4", offers=40)
        unclear.assessment.clarity = 4  # ТЗ мутное
        risky = best("5", offers=40)
        risky.assessment.risk = "medium"
        flawed = best("6", offers=40)
        flawed.assessment.problems = ["в письме не названа цена"]
        unsure = best("7", offers=40)
        unsure.assessment.can_execute = False
        for item in (weak, unclear, risky, flawed, unsure):
            assert await app.auto_act(OWNER, item) is None
        app._queued.clear()
        await db.kv_set(f"sessions:{OWNER}", {})
        assert await app.auto_act(OWNER, best("8", offers=40)) is None  # входа на биржу нет — некуда
        await db.kv_set(f"sessions:{OWNER}", {"kwork": True})
        app.registry = exchange(window=None)  # биржу только что прочитали впервые: сравнивать не с чем
        assert await app.auto_act(OWNER, best("8", offers=40)) is None
        app.registry = exchange(window=bot_module.AUTO_FRESH_SEC + 1)  # читали давно: заказ мог висеть часами
        assert await app.auto_act(OWNER, best("8", offers=40)) is None
    finally:
        await db.close()


async def test_auto_reply_is_sent_reported_and_the_list_does_not_repeat_it(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        app.registry = exchange()
        sent = stub_sending(app, monkeypatch)
        await kept(db, best(offers=40))
        await kept(db, best("2", offers=40, fit=5, title="Слабый заказ"))  # его человек получит карточкой
        app.spawn(app.sender_loop())
        assert await app.auto_act(OWNER, best(offers=40)) == "auto_replies"
        assert await app.deliver() == 1
        assert len(app.bot.sent) == 1 and "Слабый заказ" in app.bot.sent[0]  # списком — только неподошедшее
        await drained(app)
        assert sent == [(OWNER, "1", REPLY)]
        assert ("kwork", "1") in await app.replied_keys(OWNER)
        assert await db.count_delivered(OWNER) == 2
        assert app.replies_left(OWNER, "kwork") == app.config.auto.max_daily_replies - 1
        numbers = (await app.stats.snapshot())["today"]
        assert numbers["auto"] == 1 and numbers["sent"] == 0
        assert "Авто-отклик</b> — уже ушёл на биржу" in app.bot.sent[-1]
        assert_well_formed(app.bot.sent)
        line = await app.auto_line(OWNER)
        assert line == f"⚡ Авто-отклики: работает · сегодня отправлено 1 из {LIMIT}"
    finally:
        await db.close()


async def test_scan_queues_a_suitable_order_right_away(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        chain, engine = stub_chain(GOOD_PARTS)
        app = make_app(db, chain)
        app.owner_id = OWNER
        app.config.mode, app.config.auto.auto_replies = "auto", True

        async def fetch(quick=False):
            return [_order()]

        app.registry = SimpleNamespace(
            statuses={}, fetched={"kwork"}, fetch_orders=fetch, fresh_window=lambda platform: 5.0
        )
        await save_persona(db, OWNER, PERSONA)
        await db.kv_set("sessions:1", {"kwork": True})
        await app.run_scan()
        assert engine.calls == 1
        assert app._queued == {(OWNER, "kwork", "1")} and app.bot.sent == []  # не списком — отчётом
        assert app.replies_left(OWNER, "kwork") == app.config.auto.max_daily_replies  # лимит не тронут
    finally:
        await db.close()


async def test_the_very_first_send_may_be_automatic(tmp_path, monkeypatch):
    """Прежде «Молния» ждала, пока человек сам отправит первый отклик, — в авто-режиме бот
    просил сделать это руками. Теперь не ждёт."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=("lightning",))
        app.registry = exchange()
        sent = stub_sending(app, monkeypatch)
        await kept(db, best())
        app.spawn(app.sender_loop())
        assert await app.auto_act(OWNER, best()) == "lightning"
        await drained(app)
        assert sent == [(OWNER, "1", REPLY)]
        assert not any("ждёт тебя" in text for text in app.bot.sent)  # никаких «отправь первый сам»
        assert "Молния</b> — отклик уже ушёл" in app.bot.sent[0]
        assert await db.kv_get("send_ok:1") is True  # вход проверен автоотправкой, а не руками
    finally:
        await db.close()


# --- работа: только после отклика и только своему человеку ---


async def test_auto_job_starts_only_after_a_reply_and_touches_only_that_person(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=("auto_replies", "auto_jobs"))
        app.registry = exchange()
        runs: list[tuple[int, str, bool]] = []

        async def fake_run(order, folder, requester, issues, auto):
            runs.append((requester, order.external_id, auto))

        monkeypatch.setattr(app, "_run_job", fake_run)
        await approve(db, USER, MINE)  # второй человек с доступом к боту
        sent = stub_sending(app, monkeypatch)
        item = best(offers=40)
        await kept(db, item)
        app.spawn(app.sender_loop())
        assert await app.auto_act(OWNER, item) == "auto_replies"
        assert await db.job_get("kwork", "1") is None  # отклик ещё не ушёл — работу не начинаем
        await drained(app)
        await asyncio.sleep(0.05)
        assert sent == [(OWNER, "1", REPLY)]
        assert runs == [(OWNER, "1", True)]  # отклик ушёл — заказ в работу
        assert app.bot.chats == [OWNER, OWNER]  # отчёт и «взял в работу» — только ему
        assert sum("Авто-режим взял" in text for text in app.bot.sent) == 1
        # заказ остаётся открытым для остальных: со своего аккаунта они отвечают сами
        row = await db.get_order_full("kwork", "1")
        assert row["status"] == "replied"
        assert ("kwork", "1") in {(r["platform"], r["external_id"]) for r in await db.undelivered(USER, 6)}
    finally:
        await db.close()


async def test_auto_job_skips_what_the_person_cannot_do(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=("auto_replies", "auto_jobs"))
        app.registry = exchange()
        runs: list[str] = []

        async def fake_run(order, folder, requester, issues, auto):
            runs.append(order.external_id)

        monkeypatch.setattr(app, "_run_job", fake_run)
        no_pacing(monkeypatch)  # пауза между автоотправками в тесте не нужна
        stub_sending(app, monkeypatch)
        app.spawn(app.sender_loop())
        huge, cheap = best("1", offers=40), best("2", offers=40, budget_min=500, budget_max=900)
        huge.assessment.hours = 200  # по оценке — непосильно; второй не окупится
        await kept(db, huge)
        await kept(db, cheap)
        await app.auto_act(OWNER, huge)
        await app.auto_act(OWNER, cheap)
        await drained(app)
        await asyncio.sleep(0.05)
        assert runs == []  # отклики ушли, а работы по ним бот не берёт
        assert len(app.bot.chats) == 2
    finally:
        await db.close()


async def test_manual_reply_in_auto_mode_also_starts_the_job(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=("auto_jobs",))
        runs: list[tuple[int, str, bool]] = []

        async def fake_run(order, folder, requester, issues, auto):
            runs.append((requester, order.external_id, auto))

        monkeypatch.setattr(app, "_run_job", fake_run)
        await kept(db, best(offers=40))
        await app.report_send(OWNER, await db.get_order("kwork", "1"), SendResult(True, "ок"))
        await asyncio.sleep(0.05)  # работа запускается фоновой задачей
        assert runs == [(OWNER, "1", True)]
        # в ручном режиме кнопка «📤» работой не оборачивается
        app.config.mode = "manual"
        await kept(db, best("2", offers=40))
        await app.report_send(OWNER, await db.get_order("kwork", "2"), SendResult(True, "ок"))
        await asyncio.sleep(0.05)
        assert runs == [(OWNER, "1", True)]
    finally:
        await db.close()


# --- режим у каждого свой ---


async def test_each_person_has_their_own_mode_and_switches(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.owner_id = OWNER
        await approve(db, USER, MINE)
        app.config.auto.lightning = True  # у владельца «Молния» включена
        assert await app.person_mode(USER) == "manual"
        mine = await app.person_auto(USER)
        assert not (mine.auto_replies or mine.auto_jobs or mine.lightning)  # у пользователя всё выключено

        await app.cb_mode(FakeCallback(USER, "mode:auto"))
        await app.cb_auto(FakeCallback(USER, "cfg:lightning"))
        assert await app.person_mode(USER) == "auto"
        assert await db.kv_get(f"{bot_module.MODE_KV}:{USER}") == "auto"
        assert await db.kv_get(f"{bot_module.AUTO_KV}:{USER}") == {
            "auto_replies": False,
            "auto_jobs": False,
            "lightning": True,
        }
        # режим владельца не тронут
        assert app.config.mode == "manual" and app.config.auto.lightning
        assert await app.person_mode(OWNER) == "manual"
        assert await db.kv_get(bot_module.MODE_KV) is None
        assert await db.kv_get(bot_module.AUTO_KV) is None

        panel = await app.mode_panel(USER)
        assert callbacks(panel) == [
            "mode:manual", "mode:auto", "mode:off", "cfg:auto_replies", "cfg:auto_jobs", "cfg:lightning"
        ]
        labels = [button.text for row in panel.inline_keyboard for button in row]
        assert "● 🤖 Авто" in labels and "▪ ✋ Ручной" in labels and "⚡ Молния: вкл ✅" in labels
        assert "твой личный" in await app.mode_text(USER)
        assert "Входа на Kwork нет" in await app.mode_text(USER)

        # пауза пользователя — личная: весь бот не останавливается
        await app.cb_mode(FakeCallback(USER, "mode:off"))
        assert await app.person_mode(USER) == "off" and await app.user_notify_mode(USER) == "muted"
        assert not app.paused and await app.person_mode(OWNER) == "manual"
        await app.cb_mode(FakeCallback(USER, "mode:auto"))  # снял с паузы — авто-режим не потерян
        assert await app.person_mode(USER) == "auto" and await app.user_notify_mode(USER) == "all"

        board = main_menu(is_owner=False, paused=False, persona_filled=True)
        assert BTN_MODE in [button.text for row in board.keyboard for button in row]
    finally:
        await db.close()


async def test_switches_say_what_the_bot_will_do_from_now_on(tmp_path):
    chain, _engine = stub_chain(GOOD_PARTS)
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db, chain)
        app.owner_id = OWNER
        await approve(db, USER, MINE)
        click = FakeCallback(USER, "cfg:auto_jobs")
        await app.cb_auto(click)
        assert "как только отклик по заказу ушёл" in click.answers[-1]
        click = FakeCallback(USER, "cfg:lightning")
        await app.cb_auto(click)
        assert "отправляет сам" in click.answers[-1] and "передай вход на Kwork" in click.answers[-1]
        assert await app.auto_line(USER) == "⚡ Молния: ждёт входа на Kwork — панель «🌐 Биржи»"
        click = FakeCallback(USER, "cfg:auto_replies")
        await app.cb_auto(click)
        assert "в режиме «Авто» бот сам отправляет отклики" in click.answers[-1]
        assert "Переключатель заработает в режиме «Авто»" in click.answers[-1]  # режим пока ручной
        assert await app.auto_line(USER) == "⚡ Молния: ждёт входа на Kwork — панель «🌐 Биржи»"
        click = FakeCallback(USER, "cfg:lightning")
        await app.cb_auto(click)
        assert click.answers[-1] == "Молния: выключено"
        assert await app.auto_line(USER) is None
        msg, shown = message(USER)
        await app.cmd_status(msg)
        assert "Режим: <b>ручной</b>" in shown[0][0] and "авто-отклики" not in shown[0][0]
        assert_well_formed([shown[0][0]])
    finally:
        await db.close()


async def test_user_in_auto_mode_gets_their_own_reply_sent_from_their_account(tmp_path, monkeypatch):
    engine = Named()
    app, db = await build(tmp_path, engine)
    try:
        await approve(db, USER, MINE)
        await passed_order(db, "1", "Сделать парсер товаров")
        await db.kv_set(f"sessions:{USER}", {"kwork": True})
        await app.cb_mode(FakeCallback(USER, "mode:auto"))
        await app.cb_auto(FakeCallback(USER, "cfg:auto_replies"))
        app.bot.sent.clear()  # «Режим: автоматический» — ответ на кнопку, не доставка
        app.registry = exchange()
        sent = stub_sending(app, monkeypatch)
        assert await app.deliver() == 1
        assert app._queued == {(USER, "kwork", "1")}  # его черновик — в очередь, а не карточкой
        assert app.bot.sent == []  # о заказе он узнает из отчёта отправки
        assert "Пётр" in engine.prompts[-1] and "Владимир" not in engine.prompts[-1]
        app.spawn(app.sender_loop())
        await drained(app)
        assert sent == [(USER, "1", GOOD_REPLY)]
        assert ("kwork", "1") in await app.replied_keys(USER) and not await app.replied_keys(OWNER)
        assert app.replies_left(USER, "kwork") == app.config.auto.max_daily_replies - 1
        assert app.replies_left(OWNER, "kwork") == app.config.auto.max_daily_replies
    finally:
        await db.close()


async def test_weak_order_still_comes_to_the_user_as_a_card(tmp_path):
    engine = Named(fit=4)  # по анкете пользователя заказ подходит плохо
    app, db = await build(tmp_path, engine)
    try:
        await approve(db, USER, MINE)
        await passed_order(db, "1", "Сделать парсер товаров")
        await db.kv_set(f"sessions:{USER}", {"kwork": True})
        await app.cb_mode(FakeCallback(USER, "mode:auto"))
        await app.cb_auto(FakeCallback(USER, "cfg:auto_replies"))
        app.bot.sent.clear()
        app.registry = exchange()
        assert await app.deliver() == 1
        assert not app._queued and len(app.bot.sent) == 1 and "Черновик отклика" in app.bot.sent[0]
    finally:
        await db.close()


async def test_order_waiting_for_auto_sending_is_shown_to_nobody_else_and_vice_versa(tmp_path):
    engine = Named()
    app, db = await build(tmp_path, engine)
    try:
        await approve(db, USER, MINE)
        await passed_order(db, "1", "Сделать парсер товаров")
        weak = _order(external_id="2", title="Второй заказ", url="https://kwork.ru/projects/2")
        await db.add_orders([weak])
        await db.save_decision("kwork", "2", passed=True)
        app.registry = exchange()
        app._queued = {(USER, "kwork", "1"), (OWNER, "kwork", "2")}
        # пользователю — только второй: первый ждёт его автоотправку; второй ждёт только владельца
        assert await app.deliver() == 1 and len(app.bot.sent) == 1
        assert "Второй заказ" in app.bot.sent[0] and "Черновик отклика" in app.bot.sent[0]
        app._queued.clear()
        assert await app.deliver() == 2  # очередь опустела: первый — пользователю, второй — владельцу
    finally:
        await db.close()


# --- лимит и неудачи считаются на каждого ---


async def test_daily_limit_and_failures_are_counted_per_person(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.owner_id = OWNER
        await approve(db, USER, MINE)
        await app.cb_mode(FakeCallback(USER, "mode:auto"))
        await app.cb_auto(FakeCallback(USER, "cfg:lightning"))
        app.config.auto.lightning = True
        for _ in range(app.config.auto.max_daily_replies):
            app.count_reply(OWNER, "kwork")
        assert app.replies_left(OWNER, "kwork") == 0 < app.replies_left(USER, "kwork")

        await app.auto_failed(USER, best("1"), "lightning", "Kwork не открыл страницу заказа")
        await app.auto_failed(USER, best("2"), "lightning", "Kwork не открыл страницу заказа")
        assert not (await app.person_auto(USER)).lightning  # себе он авто-отправку выключил…
        assert app.config.auto.lightning  # …а у владельца она работает
        assert "2-я неудача подряд" in app.bot.sent[-1]
    finally:
        await db.close()


async def test_turning_the_sender_off_while_the_order_waits_cancels_the_sending(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        app.registry = exchange()
        sent = stub_sending(app, monkeypatch)
        await kept(db, best(offers=40))
        app.spawn(app.sender_loop())
        await app.auto_act(OWNER, best(offers=40))
        app.config.mode = "manual"  # передумал, пока заказ ждал в очереди
        await drained(app)
        assert sent == [] and app.bot.sent == []
        assert await app.deliver() == 1  # заказ вернулся в список
    finally:
        await db.close()
