"""Паузы авто-отправки — как человек, а не очередь (просьба владельца 2026-12-14: «умная задержка,
чтобы не поймать бан»): выдержка перед откликом, лимит в час, ночь и пауза после неудачи."""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

from flbot.config import Env
from flbot.db import Database
from flbot.platforms import browser
from flbot.platforms.browser import SendResult
from flbot.telegram import bot as bot_module
from flbot.telegram.bot import BotApp
from tests.test_auto_mode import LIMIT, OWNER, exchange, kept, owner_app, stub_sending
from tests.test_sessions_transfer import TOKEN, FakeCallback, make_app
from tests.test_speed_lightning import REPLY, best, regular
from tests.test_subscription import assert_well_formed
from tests.test_user_drafts import USER

REAL_HOLDS = dict(BotApp.HOLDS)  # настоящие выдержки — пока общая оснастка не обнулила их
MINUTE = 60


def test_real_holds_are_human():
    """Человек читает заказ и пишет ответ: «Молния» быстрее, но не молнией по часам."""
    lightning, replies = REAL_HOLDS["lightning"], REAL_HOLDS["auto_replies"]
    assert 30 <= lightning[0] <= lightning[1] <= 3 * MINUTE
    assert 3 * MINUTE <= replies[0] <= replies[1] <= 20 * MINUTE
    assert lightning[1] < replies[0]


@pytest.mark.parametrize(
    "hour,night", [(22, False), (23, True), (0, True), (3, True), (6, True), (7, False), (12, False)]
)
def test_night_is_from_eleven_pm_to_seven_am_moscow_time(hour: int, night: bool):
    assert BotApp.quiet_hours(datetime(2026, 12, 14, hour, 0, tzinfo=bot_module.MSK)) is night


async def test_hold_is_a_random_wait_and_three_times_longer_at_night(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        monkeypatch.setattr(app, "quiet_hours", lambda now=None: False)  # день, что ни на есть
        monkeypatch.setattr(app, "HOLDS", {"lightning": (45, 150), "auto_replies": (240, 900)})
        monkeypatch.setattr(bot_module.random, "uniform", lambda low, high: low)
        assert app.hold("lightning") == 45 and app.hold("auto_replies") == 240  # минимумы
        monkeypatch.setattr(bot_module.random, "uniform", lambda low, high: high)
        assert app.hold("lightning") == 150 and app.hold("auto_replies") == 900  # максимумы
        assert app.hold("unknown") == 0
        monkeypatch.setattr(app, "quiet_hours", lambda now=None: True)
        assert app.hold("lightning") == 450 and app.hold("auto_replies") == 2700  # ночью — втрое
    finally:
        await db.close()


async def test_an_auto_reply_on_an_order_without_rivals_leaves_as_fast_as_lightning(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        monkeypatch.setattr(app, "quiet_hours", lambda now=None: False)
        monkeypatch.setattr(app, "HOLDS", {"lightning": (45, 150), "auto_replies": (240, 900)})
        monkeypatch.setattr(bot_module.random, "uniform", lambda low, high: low)
        few, many, unknown = best("1", offers=bot_module.FAST_OFFERS), regular("2"), best("3", offers=None)
        assert app.uncrowded(few) and not app.uncrowded(many) and not app.uncrowded(None)
        assert not app.uncrowded(unknown)  # сколько конкурентов — неизвестно: пауза обычная
        assert app.hold("auto_replies", few) == 45  # чуть ли не первый: важнее успеть
        assert app.hold("auto_replies", many) == 240 and app.hold("auto_replies", unknown) == 240
        assert app.hold("auto_replies") == 240 and app.hold("lightning", many) == 45  # как было
    finally:
        await db.close()


async def test_an_auto_reply_waits_out_its_hold_before_it_leaves(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        app.registry = exchange()
        monkeypatch.setattr(app, "HOLDS", {"lightning": (0, 0), "auto_replies": (0.3, 0.3)})
        item = regular()
        await kept(db, item)
        sent = stub_sending(app, monkeypatch)
        app.spawn(app.sender_loop())
        assert await app.auto_act(OWNER, item) == "auto_replies"
        await asyncio.sleep(0.1)
        assert sent == []  # письмо готово, но человек ещё «пишет»
        for _ in range(150):
            if sent:
                break
            await asyncio.sleep(0.02)
        assert sent == [(OWNER, "1", REPLY)]
    finally:
        await db.close()


async def test_lightning_does_not_wait_behind_a_slow_reply(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=("auto_replies", "lightning"))
        app.registry = exchange()
        monkeypatch.setattr(app, "HOLDS", {"lightning": (0.05, 0.05), "auto_replies": (3.0, 3.0)})
        slow, fast = regular(), best("2")
        await kept(db, slow)
        await kept(db, fast)
        sent = stub_sending(app, monkeypatch)
        app.spawn(app.sender_loop())
        assert await app.auto_act(OWNER, slow) == "auto_replies"  # встал первым — с длинной выдержкой
        assert await app.auto_act(OWNER, fast) == "lightning"  # «Молния» — следом, но уйдёт раньше
        for _ in range(150):
            if sent:
                break
            await asyncio.sleep(0.02)
        assert [key for _, key, _ in sent] == ["2"]
        assert (OWNER, "kwork", "1") in app._queued  # обычный отклик ещё держат
        await asyncio.sleep(0.1)
        assert [key for _, key, _ in sent] == ["2"]
    finally:
        await db.close()


async def test_daily_limit_cannot_leave_in_one_hour(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        app.registry = exchange()
        monkeypatch.setattr(app, "quiet_hours", lambda now=None: False)  # проверяем дневной лимит
        hourly = bot_module.AUTO_HOURLY
        for _ in range(hourly):
            app.count_reply(OWNER, "kwork")
        assert app.replies_left(OWNER, "kwork") == LIMIT - hourly  # за сутки ещё можно
        assert await app.auto_act(OWNER, regular()) is None  # но не в этот час: придёт карточкой
        assert app.hourly_left(USER, "kwork") == hourly  # лимит у каждого свой
        assert app.hourly_left(OWNER, "flru") == hourly  # и на каждой бирже свой
        app._auto_log[(OWNER, "kwork")][0] -= 3601  # час спустя первое место освобождается
        assert await app.auto_act(OWNER, regular()) == "auto_replies"
        app._queued.clear()

        monkeypatch.setattr(app, "quiet_hours", lambda now=None: True)
        assert app.hourly_cap() == bot_module.AUTO_NIGHT_HOURLY == 1
        # ночью и оставшиеся за час три не в счёт: окно одно, лимит в нём меньше
        assert app.hourly_left(OWNER, "kwork") == 1 - (hourly - 1)
    finally:
        await db.close()


async def test_a_failure_pauses_auto_sending_on_that_exchange(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=("auto_replies",))
        app.registry = exchange()
        item = regular()
        await kept(db, item)

        async def refused(chat_id, order, text):
            return SendResult(False, "Страница заказа не открылась: TimeoutError")

        monkeypatch.setattr(app, "send_offer", refused)
        await app.auto_send(OWNER, item, "auto_replies")
        low, high = (part * MINUTE for part in bot_module.PAUSES[0])
        assert low <= app.cooling(OWNER, "kwork") <= high
        assert await app.auto_act(OWNER, regular("2")) is None  # бирже, которая отказала, — тишина
        assert not app.cooling(USER, "kwork")  # пауза у одного человека
        line = await app.auto_line(OWNER)
        assert "отдыхает до" in line and "после неудачи" in line
        assert_well_formed([line, *app.bot.sent])
        assert app.config.auto.auto_replies  # одна неудача — переключатели на месте

        app.config.auto.lightning = False
        await app.cb_auto(FakeCallback(OWNER, "cfg:lightning"))  # человек разобрался и включил сам
        assert not app.cooling(OWNER, "kwork")  # пауза кончилась его решением
    finally:
        await db.close()


async def test_a_closed_order_is_not_the_exchange_refusing(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        item = regular()
        await kept(db, item)

        async def closed(chat_id, order, text):
            return SendResult(False, "Kwork не открыл страницу заказа", closed=True)

        monkeypatch.setattr(app, "send_offer", closed)
        await app.auto_send(OWNER, item, "auto_replies")
        assert not app.cooling(OWNER, "kwork")
        assert app._auto_fails.get(OWNER, 0) == 0  # закрытый заказ — не шаг к выключению
        assert "уже закрыт" in app.bot.sent[-1] and "Это не сбой" in app.bot.sent[-1]
        assert_well_formed(app.bot.sent)
    finally:
        await db.close()


async def test_home_says_that_auto_replies_are_off(tmp_path):
    """Владелец стоял в режиме «Авто» и три дня не знал, что авто-отклики выключены: заказы шли,
    откликов не было. Теперь «Главное» говорит об этом прямо, пока он их не включит."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=())
        assert await app.auto_line(OWNER) == bot_module.AUTO_OFF_HINT
        home, _muted = await app.home_text(OWNER)
        assert bot_module.AUTO_OFF_HINT in home
        app.config.mode = "manual"  # в ручном режиме выключенные переключатели — не новость
        assert await app.auto_line(OWNER) is None
        app.config.mode = "auto"

        await db.kv_set(f"auto_stopped:{OWNER}", True)  # выключил сам бот после неудач
        app.config.mode = "manual"
        assert await app.auto_line(OWNER) == bot_module.AUTO_STOPPED_HINT  # об этом — в любом режиме
        app.config.mode = "auto"

        await app.cb_auto(FakeCallback(OWNER, "cfg:lightning"))  # человек включил — напоминание ушло
        assert "Молния" in await app.auto_line(OWNER)
        assert await db.kv_get(f"auto_stopped:{OWNER}") is None
    finally:
        await db.close()


async def test_the_reply_day_begins_at_moscow_midnight(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)

        class Clock(datetime):
            moment = datetime(2026, 12, 14, 0, 30, tzinfo=bot_module.MSK)  # в UTC ещё 13-е

            @classmethod
            def now(cls, tz=None):
                return cls.moment.astimezone(tz) if tz else cls.moment.replace(tzinfo=None)

        monkeypatch.setattr(bot_module, "datetime", Clock)
        limit = app.config.auto.max_daily_replies
        app.count_reply(1, "kwork")
        assert app._replies["date"] == "20261214"
        Clock.moment = datetime(2026, 12, 14, 23, 59, tzinfo=bot_module.MSK)
        assert app.replies_left(1, "kwork") == limit - 1  # весь день один
        Clock.moment = datetime(2026, 12, 15, 0, 0, tzinfo=bot_module.MSK)
        assert app.replies_left(1, "kwork") == limit  # в Москве полночь — сутки новые
    finally:
        await db.close()


async def test_the_owner_gets_his_auto_replies_switched_on_once_by_the_bot_itself(tmp_path):
    """Владелец попросил «сделай все биржи авто сам»: включить ему отклики бот обязан сам, а не
    ждать кнопок. Один раз — дальше его настройки неприкосновенны, и свежая установка стартует
    с выключенной автоматикой, как и раньше."""
    db = await Database.open(tmp_path / "bot.db")
    fresh = await Database.open(tmp_path / "fresh.db")
    paid_db = await Database.open(tmp_path / "paid.db")
    try:
        app = make_app(fresh)
        app.owner_id = 1
        await app.restore_state()  # ещё нет сохранённой автоматики — включать нечего
        assert not app.config.auto.lightning and app.owner_replies_note == ""
        assert await fresh.kv_get(bot_module.OWNER_REPLIES_KV) is True  # и повторно это решение не всплывёт

        app = make_app(db)
        app.owner_id = 1
        await db.kv_set("mode", "auto")
        await db.kv_set("auto_config", {"lightning": False, "auto_replies": False, "auto_jobs": True})
        await app.restore_state()
        auto = app.config.auto
        assert auto.lightning and auto.auto_replies and auto.auto_jobs  # отклики включил, остальное не тронул
        assert auto.auto_delivery  # …кроме того, что просил 16.12: «полная автоматизация всего»
        saved = await db.kv_get("auto_config")
        assert saved["lightning"] is True and saved["auto_replies"] is True  # и так сохранил
        assert "Включил тебе" in app.owner_replies_note
        assert_well_formed([app.owner_replies_note])

        app.config.auto.lightning = False  # потом выключил сам
        await app.save_person_auto(1, app.config.auto)
        app.owner_replies_note = ""
        await app.restore_state()
        assert not app.config.auto.lightning and app.owner_replies_note == ""  # бот больше не вмешивается

        paid = make_app(paid_db)
        paid.env = Env(telegram_bot_token=TOKEN, payment_text="Подписка: 15 000 ₽ в месяц")
        paid.owner_id = 1
        await paid_db.kv_set("auto_config", {"lightning": False, "auto_replies": False})
        await paid.restore_state()
        assert not paid.config.auto.lightning and paid.owner_replies_note == ""  # там автоматика не положена
    finally:
        await db.close()
        await fresh.close()
        await paid_db.close()


async def test_the_owner_gets_full_automation_switched_on_once(tmp_path):
    """«Нужна полная автоматизация всего» (2026-12-16): бот стоял на паузе, а готовую работу не
    отдавал заказчику сам. Один раз бот включает режим «Авто» и выключенные переключатели — дальше
    настройки владельца неприкосновенны, и свежая установка стартует как раньше."""
    db = await Database.open(tmp_path / "bot.db")
    fresh = await Database.open(tmp_path / "fresh.db")
    paid_db = await Database.open(tmp_path / "paid.db")
    try:
        app = make_app(fresh)
        app.owner_id = 1
        await app.restore_state()
        assert app.config.mode == "manual" and app.owner_replies_note == ""
        assert await fresh.kv_get(bot_module.OWNER_FULL_AUTO_KV) is True  # и повторно это решение не всплывёт

        app = make_app(db)
        app.owner_id = 1
        await db.kv_set("mode", "off")
        await db.kv_set(
            "auto_config",
            {"lightning": True, "auto_replies": True, "auto_jobs": True, "auto_delivery": False},
        )
        await app.restore_state()
        assert app.config.mode == "auto" and app.config.auto.auto_delivery
        assert await db.kv_get("mode") == "auto"
        assert (await db.kv_get("auto_config"))["auto_delivery"] is True
        note = app.owner_replies_note
        assert "Полная автоматизация" in note and "режим «Авто»" in note and "«Авто-сдачу»" in note
        assert "«Молнию»" not in note and "«Авто-отклики»" not in note  # что уже работало — не засчитано
        assert_well_formed([note])

        app.config.mode, app.config.auto.auto_delivery = "off", False  # потом сам всё выключил
        await db.kv_set("mode", "off")
        await app.save_person_auto(1, app.config.auto)
        app.owner_replies_note = ""
        await app.restore_state()
        assert app.config.mode == "off" and not app.config.auto.auto_delivery
        assert app.owner_replies_note == ""  # бот больше не вмешивается

        paid = make_app(paid_db)
        paid.env = Env(telegram_bot_token=TOKEN, payment_text="Подписка: 15 000 ₽ в месяц")
        paid.owner_id = 1
        await paid_db.kv_set("auto_config", {"lightning": True, "auto_replies": True})
        await paid.restore_state()
        assert paid.config.mode == "manual" and not paid.config.auto.auto_delivery
        assert paid.owner_replies_note == ""  # там автоматика не положена
    finally:
        await db.close()
        await fresh.close()
        await paid_db.close()


async def test_a_freelancer_login_is_found_by_the_orders_of_that_exchange(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        assert browser.login_platform("freelancer") == "freelancercom"
        assert browser.order_platform("freelancercom") == "freelancer"
        for same in ("kwork", "flru", "mql5", "workzilla"):
            assert browser.login_platform(same) == browser.order_platform(same) == same
        await db.kv_set("sessions:1", {"freelancercom": True})
        assert not await app.can_send("freelancer", 1)  # отправка на Freelancer.com пока не подключена
        monkeypatch.setattr(bot_module, "SEND_PLATFORMS", {"kwork", "freelancer"})
        assert await app.can_send("freelancer", 1)  # подключат — вход этого человека уже найдётся
        facts = await app.assistant_facts(1)
        assert facts.logins == ("freelancer",)  # ассистент называет биржу, а не ключ входа
    finally:
        await db.close()
