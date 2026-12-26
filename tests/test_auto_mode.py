"""Авто-режим — личный у каждого: режим и переключатели хранятся по людям, «Молния» и
«Авто-отклики» отправляют отклики сами (без «отправь первый руками»), а работу бот берёт
только после того, как заказчик оформил заказ из отклика, и только для того, кто откликнулся."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from flbot.core.persona import save_persona
from flbot.db import Database
from flbot.platforms.browser import SendResult
from flbot.platforms.kwork_cabinet import ORDERED, SENT, OfferState
from flbot.telegram import bot as bot_module
from flbot.telegram.keyboards import BTN_MODE, main_menu
from tests.test_bot_parts import GOOD_PARTS, GOOD_REPLY, PERSONA, _order, stub_chain
from tests.test_live_orders import message
from tests.test_sessions_transfer import FakeCallback, callbacks, make_app
from tests.test_speed_lightning import REPLY, best, drained, regular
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
    for name in ("auto_replies", "auto_jobs", "auto_delivery", "lightning"):
        setattr(app.config.auto, name, name in switches)
    await db.kv_set(f"sessions:{OWNER}", {"kwork": True})
    await save_persona(db, OWNER, PERSONA)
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
        plain = regular()  # «Молнии» не годится: по анкете слабее и конкурентов заметно
        app.config.mode = "manual"
        assert await app.auto_act(OWNER, plain) is None  # ручной режим: заказ придёт карточкой

        app.config.mode = "auto"
        assert await app.auto_act(OWNER, plain) == "auto_replies"
        # стоящий в очереди ещё не отправлен: прежний авто-режим списывал лимит за один показ
        assert app.replies_left(OWNER, "kwork") == app.config.auto.max_daily_replies
        app._queued.clear()
        weak = regular("3", fit=5)  # соответствие анкете ниже порога
        unclear = regular("4")
        unclear.assessment.clarity = 4  # ТЗ мутное
        risky = regular("5")
        risky.assessment.risk = "medium"
        flawed = regular("6")
        flawed.assessment.problems = ["в письме не названа цена"]
        unsure = regular("7")
        unsure.assessment.can_execute = False
        for item in (weak, unclear, risky, flawed, unsure):
            assert await app.auto_act(OWNER, item) is None
        app._queued.clear()
        crowded = best("9", offers=app.config.auto.max_offers + 1)  # опаздывать поздно: коннект не тратится
        assert await app.auto_act(OWNER, crowded) is None
        assert await app.auto_act(OWNER, best("10", offers=app.config.auto.max_offers)) is not None
        app._queued.clear()
        await db.kv_set(f"sessions:{OWNER}", {})
        assert await app.auto_act(OWNER, regular("8")) is None  # входа на биржу нет — некуда
        await db.kv_set(f"sessions:{OWNER}", {"kwork": True})
        app.registry = exchange(window=None)  # биржу только что прочитали впервые: сравнивать не с чем
        assert await app.auto_act(OWNER, regular("8")) is None
        app.registry = exchange(window=bot_module.AUTO_FRESH_SEC + 1)  # читали давно: заказ мог висеть часами
        assert await app.auto_act(OWNER, regular("8")) is None
    finally:
        await db.close()


async def test_auto_reply_is_sent_reported_and_the_list_does_not_repeat_it(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        app.registry = exchange()
        sent = stub_sending(app, monkeypatch)
        await kept(db, regular())
        await kept(db, regular("2", fit=5, title="Слабый заказ"))  # его человек получит карточкой
        app.spawn(app.sender_loop())
        assert await app.auto_act(OWNER, regular()) == "auto_replies"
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


# --- работа: только после оформленного заказа и только своему человеку ---


def offer(state: str, want_id: str = "1", *, title: str = "Сделать парсер товаров") -> OfferState:
    """Отклик в кабинете Kwork — в заданном состоянии: висит или заказчик оформил по нему заказ."""
    return OfferState(
        want_id=want_id,
        state=state,
        title=title,
        price=5000,
        days=3,
        customer_id="900",
        customer_login="customer_one",
    )


def job_recorder(app, monkeypatch) -> list[tuple[int, str, bool]]:
    """Вместо исполнителя — запись, для кого и по какому заказу работа началась."""
    runs: list[tuple[int, str, bool]] = []

    async def fake_run(order, folder, requester, issues, auto):
        runs.append((requester, order.external_id, auto))

    monkeypatch.setattr(app, "_run_job", fake_run)
    return runs


async def test_sent_reply_never_starts_the_job_the_approved_order_does(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=("auto_replies", "auto_jobs"))
        app.registry = exchange()
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)  # папка работы — во временной
        runs = job_recorder(app, monkeypatch)
        await approve(db, USER, MINE)  # второй человек с доступом к боту
        sent = stub_sending(app, monkeypatch)
        item = regular()
        await kept(db, item)
        app.spawn(app.sender_loop())
        assert await app.auto_act(OWNER, item) == "auto_replies"
        await drained(app)
        await asyncio.sleep(0.05)
        assert sent == [(OWNER, "1", REPLY)]
        assert runs == []  # отклик ушёл — работы нет: заказчик ещё не оформлял заказ
        await app.track_offers(OWNER, [offer(SENT)])  # в кабинете отклик просто висит
        await asyncio.sleep(0.05)
        assert runs == [] and "оформил заказ" not in "".join(app.bot.sent)

        await app.track_offers(OWNER, [offer(ORDERED)])  # заказчик оформил заказ из отклика
        await asyncio.sleep(0.05)
        assert runs == [(OWNER, "1", True)]
        said = "".join(app.bot.sent)
        assert "Заказчик оформил заказ" in said and "🤖 Выполняю ТЗ сам" in said
        # заказ остаётся открытым для остальных: со своего аккаунта они отвечают сами
        row = await db.get_order_full("kwork", "1")
        assert row["status"] == "replied"
        assert ("kwork", "1") in {(r["platform"], r["external_id"]) for r in await db.undelivered(USER, 6)}
        # то же изменение второй раз — не событие
        app.bot.sent.clear()
        await app.track_offers(OWNER, [offer(ORDERED)])
        assert app.bot.sent == [] and runs == [(OWNER, "1", True)]
    finally:
        await db.close()


async def test_approved_order_found_at_first_sight_is_announced_but_not_taken(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=("auto_jobs",))
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        runs = job_recorder(app, monkeypatch)
        # бот только начал следить за кабинетом: заказ оформлен раньше — вдруг он уже неактуален
        await app.track_offers(OWNER, [offer(ORDERED, "77", title="Старый заказ")])
        await asyncio.sleep(0.05)
        assert runs == []
        assert "Заказчик оформил заказ" in "".join(app.bot.sent)
        assert "Нажми «🛠 Выполнить ТЗ»" in "".join(app.bot.sent)
    finally:
        await db.close()


async def test_auto_job_waits_when_it_cannot_start_and_comes_back_by_itself(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=("auto_jobs",))
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        runs = job_recorder(app, monkeypatch)
        huge = regular()
        huge.assessment.hours = 200  # по оценке — непосильно
        await kept(db, huge)
        await app.track_offers(OWNER, [offer(SENT)])
        await app.track_offers(OWNER, [offer(ORDERED)])
        await asyncio.sleep(0.05)
        assert runs == []  # отклики ушли, а слишком крупную работу бот не берёт
        assert "Работа оценена в 200 ч" in "".join(app.bot.sent)

        app.bot.sent.clear()
        app.config.auto.max_jobs = 0  # все слоты заняты
        await app.track_offers(OWNER, [offer(SENT), offer(SENT, "2", title="Второй")])
        await app.track_offers(OWNER, [offer(SENT), offer(ORDERED, "2", title="Второй")])
        await asyncio.sleep(0.05)
        assert runs == [] and "возьму этот заказ сам, как только освободится" in "".join(app.bot.sent)
        queue = await db.kv_get("autoqueue")
        assert [entry[:3] for entry in queue] == [[OWNER, "kwork", "2"]]
        app.config.auto.max_jobs = 2  # слот освободился
        await app.start_queued_jobs()
        await asyncio.sleep(0.05)
        assert runs == [(OWNER, "2", True)] and await db.kv_get("autoqueue") == []
        assert "Освободился слот" in "".join(app.bot.sent)

        # ждал слота, а человек тем временем выключил «Авто-выполнение ТЗ» — очередь забывает заказ
        app.config.auto.max_jobs = 0
        await app.track_offers(OWNER, [offer(SENT, "2"), offer(SENT, "3", title="Третий")])
        await app.track_offers(OWNER, [offer(SENT, "2"), offer(ORDERED, "3", title="Третий")])
        assert [entry[:3] for entry in await db.kv_get("autoqueue")] == [[OWNER, "kwork", "3"]]
        app.config.auto.auto_jobs = False
        await app.start_queued_jobs()
        await asyncio.sleep(0.05)
        assert runs == [(OWNER, "2", True)] and await db.kv_get("autoqueue") == []
    finally:
        await db.close()


async def test_approved_order_of_a_user_is_worked_on_for_that_user_only(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=())
        app.config.mode = "manual"  # владелец ничего не включал — его это не касается
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        runs = job_recorder(app, monkeypatch)
        await approve(db, USER, MINE)
        await db.kv_set(f"sessions:{USER}", {"kwork": True})
        await app.cb_mode(FakeCallback(USER, "mode:auto"))
        await app.cb_auto(FakeCallback(USER, "cfg:auto_jobs"))
        await kept(db, regular(), chat_id=USER)
        await app.track_offers(USER, [offer(SENT)])
        app.bot.chats.clear()
        await app.track_offers(USER, [offer(ORDERED)])
        await asyncio.sleep(0.05)
        assert runs == [(USER, "1", True)]
        assert app.bot.chats and set(app.bot.chats) == {USER}  # ни слова владельцу
        # отклик, отправленный руками с сайта, бот не знал — теперь знает: повторно не предлагает
        assert ("kwork", "1") in await app.replied_keys(USER)
        assert ("kwork", "1") not in await app.replied_keys(OWNER)
    finally:
        await db.close()


async def test_manual_reply_in_auto_mode_does_not_start_the_job_either(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=("auto_jobs",))
        runs = job_recorder(app, monkeypatch)
        await kept(db, regular())
        await app.report_send(OWNER, await db.get_order("kwork", "1"), SendResult(True, "ок"))
        await asyncio.sleep(0.05)
        assert runs == []  # отклик ушёл — работа ждёт оформленного заказа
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
            "auto_delivery": False,
            "lightning": True,
            "auto_chat": False,
            "auto_kworks": False,
            "auto_samples": False,
            "connects_pace": 2,
            "price_level": "mid",
        }
        # темп коннектов — тоже личный: у пользователя свой, у владельца не тронут
        await app.cb_auto(FakeCallback(USER, "cfg:pace"))
        assert (await app.person_auto(USER)).connects_pace == 3
        assert (await db.kv_get(f"{bot_module.AUTO_KV}:{USER}"))["connects_pace"] == 3
        assert app.config.auto.connects_pace == 2
        # цена в отклике — его выбор: по кругу середина → верх → минимум
        await app.cb_auto(FakeCallback(USER, "cfg:price"))
        assert await app.price_level(USER) == "top"
        await app.cb_auto(FakeCallback(USER, "cfg:price"))
        assert await app.price_level(USER) == "min"
        assert (await db.kv_get(f"{bot_module.AUTO_KV}:{USER}"))["price_level"] == "min"
        assert app.config.auto.price_level == "mid" and await app.price_level(OWNER) == "mid"
        assert "минимум бюджета" in await app.mode_text(USER)
        # режим владельца не тронут
        assert app.config.mode == "manual" and app.config.auto.lightning
        assert await app.person_mode(OWNER) == "manual"
        assert await db.kv_get(bot_module.MODE_KV) is None
        assert await db.kv_get(bot_module.AUTO_KV) is None

        panel = await app.mode_panel(USER)
        assert callbacks(panel) == [
            "mode:manual",
            "mode:auto",
            "mode:off",
            "cfg:auto_replies",
            "cfg:auto_jobs",
            "cfg:auto_delivery",
            "cfg:lightning",
            "cfg:auto_chat",
            "cfg:auto_kworks",
            "cfg:auto_samples",
            "cfg:pace",
            "cfg:price",
        ]
        labels = [button.text for row in panel.inline_keyboard for button in row]
        assert "● 🤖 Авто" in labels and "▪ ✋ Ручной" in labels and "⚡ Молния: вкл ✅" in labels
        assert "💰 Цена в отклике: минимум бюджета" in labels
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
        assert "как только заказчик оформит заказ из твоего отклика" in click.answers[-1]
        click = FakeCallback(USER, "cfg:auto_delivery")
        await app.cb_auto(click)
        assert "отправляет готовую работу заказчику в чат Kwork" in click.answers[-1]
        click = FakeCallback(USER, "cfg:auto_delivery")  # выключил обратно
        await app.cb_auto(click)
        assert click.answers[-1] == "Авто-сдача: выключено"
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

        for number in ("1", "2", "3"):
            await app.auto_failed(USER, best(number), "lightning", "Kwork не открыл страницу заказа")
        assert not (await app.person_auto(USER)).lightning  # себе он авто-отправку выключил…
        assert app.config.auto.lightning  # …а у владельца она работает
        assert "3-я неудача подряд" in app.bot.sent[-1]
    finally:
        await db.close()


async def test_turning_the_sender_off_while_the_order_waits_cancels_the_sending(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        app.registry = exchange()
        sent = stub_sending(app, monkeypatch)
        await kept(db, regular())
        app.spawn(app.sender_loop())
        await app.auto_act(OWNER, regular())
        app.config.mode = "manual"  # передумал, пока заказ ждал в очереди
        await drained(app)
        assert sent == [] and app.bot.sent == []
        assert await app.deliver() == 1  # заказ вернулся в список
    finally:
        await db.close()
